"""Staging + concept-map translation for the OMOP test modules (ONE implementation).

The apps collect the codes their data carries, translate them against the terminology server
(``ConceptMap/$translate``, 500 per request) and materialise ``concept_map_translations``; every OMOP Query
then joins that small table. These helpers do exactly that on desktop DuckDB, so the row tests exercise the
same table the browser builds — and a test that could not translate SKIPS, saying why, instead of asserting
concept ids that were never resolved.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any, Dict, List

import pytest

from ...viewdef.utils import quote_sql_identifier

TRANSLATIONS_TABLE = "concept_map_translations"
BATCH = 500


def stage(con, resources: List[Dict[str, Any]], table: str = "__vd_src") -> None:
    """The resources as the worker stages them: one JSON row each, in batches.

    The table name is interpolated as ONE quoted identifier (a caller may hand
    any physical name), never concatenated raw (REV-P-007).
    """
    relation = quote_sql_identifier(table)
    con.execute(f"CREATE TABLE {relation} (resource JSON)")
    lines = [json.dumps(resource) for resource in resources]
    for at in range(0, len(lines), 150):
        chunk = lines[at : at + 150]
        con.execute(f"INSERT INTO {relation} VALUES " + ", ".join("(?)" for _ in chunk), chunk)


def collect_codes(resources: List[Dict[str, Any]], code_paths: List[Dict[str, str]]) -> List[tuple]:
    """Every distinct (system, code) the resources carry, plus the declared system-less code fields."""
    seen: Dict[tuple, None] = {}

    def walk(node: Any) -> None:
        if isinstance(node, list):
            for item in node:
                walk(item)
            return
        if not isinstance(node, dict):
            return
        system, code = node.get("system"), node.get("code")
        if isinstance(system, str) and system and isinstance(code, str) and code:
            seen[(system, code)] = None
        for value in node.values():
            walk(value)

    for resource in resources:
        walk(resource)
        for path in code_paths:
            if resource.get("resourceType") != path["resource"]:
                continue
            value = resource.get(path["field"])
            if isinstance(value, str) and value:
                seen[(path["system"], value)] = None
    return sorted(seen)


def _concept_id_of(entry: Dict[str, Any], target_system: str) -> str | None:
    """The concept id one batch-response entry carries, or None when it maps nothing.

    Mirrors ``conceptIdOf`` in ``web/shared/compose/conceptMap.ts``: a per-ENTRY refusal (any non-2xx
    ``response.status``) and a ``result: false`` answer both mean "no correspondence", and a match whose
    ``equivalence`` is ``unmatched``/``disjoint`` is skipped rather than read as a concept id — so a real
    match later in the same entry still wins.
    """
    response = entry.get("response") or {}
    if not str(response.get("status", "")).startswith("2"):
        return None
    parameters = (entry.get("resource") or {}).get("parameter") or []
    for parameter in parameters:
        if parameter.get("name") == "result" and parameter.get("valueBoolean") is False:
            return None
    for parameter in parameters:
        if parameter.get("name") != "match":
            continue
        parts = parameter.get("part") or []
        equivalence = next(
            (str(part.get("valueCode")).lower() for part in parts
             if part.get("name") == "equivalence" and part.get("valueCode")),
            None,
        )
        if equivalence in ("unmatched", "disjoint"):
            continue
        for part in parts:
            coding = part.get("valueCoding") or {}
            if part.get("name") == "concept" and coding.get("system") == target_system:
                return coding.get("code") or None
    return None


def translate_into(con, resources: List[Dict[str, Any]], source: Dict[str, Any]) -> Dict[str, int]:
    """Materialise ``concept_map_translations`` from a REAL ``$translate`` run over these resources.

    The reading rules are the app's (``web/shared/compose/conceptMap.ts``), because this helper stands in
    for it: a per-entry refusal or a ``result: false`` answer is concept id ``0``, and so is a ``match``
    whose ``equivalence`` is ``unmatched``/``disjoint`` — R4 4.10.15.1 says ``result`` "can only be true
    if at least one returned match has an equivalence which is not unmatched or disjoint", so such a
    match is a note that a mapping is excluded, never a concept id (v0.0.28 QA-13-001). A response whose
    entries cannot be paired with the batch is a FAILURE, not a partial map.
    """
    codes = collect_codes(resources, source["code_paths"])
    resolved: Dict[tuple, str] = {}
    version = source.get("concept_map_version")
    for at in range(0, len(codes), BATCH):
        batch = codes[at : at + BATCH]
        entries = [
            {
                "fullUrl": f"urn:uuid:t{index}",
                "request": {"method": "POST", "url": source["operation"]},
                "resource": {
                    "resourceType": "Parameters",
                    "parameter": [
                        {"name": "url", "valueUri": source["concept_map"]},
                        {"name": "system", "valueUri": system},
                        {"name": "code", "valueCode": code},
                        # R4 spells this input `targetsystem` (the pinned server accepts any casing;
                        # a strict one would ignore an unknown name and answer in another system).
                        {"name": "targetsystem", "valueUri": source["target_system"]},
                        *(
                            [{"name": "conceptMapVersion", "valueString": str(version)}]
                            if version
                            else []
                        ),
                    ],
                },
            }
            for index, (system, code) in enumerate(batch)
        ]
        request = urllib.request.Request(
            f"{source['endpoint']}/fhir",
            data=json.dumps({"resourceType": "Bundle", "type": "batch", "entry": entries}).encode(),
            headers={"Content-Type": "application/fhir+json", "Accept": "application/fhir+json"},
        )
        try:
            with urllib.request.urlopen(request, timeout=180) as response:
                bundle = json.loads(response.read())
        except (urllib.error.URLError, OSError, ValueError) as err:
            pytest.skip(
                f"the terminology demo server is unreachable, so this data's codes cannot be translated: {err}"
            )
        answers = bundle.get("entry") or []
        if len(answers) != len(batch):
            raise AssertionError(
                f"{source['operation']} answered {len(answers)} entries for {len(batch)} codes; "
                "the batch's answers cannot be paired with its questions, so this data's map is unknown"
            )
        for (system, code), entry in zip(batch, answers):
            resolved[(system, code)] = _concept_id_of(entry, source["target_system"]) or "0"

    con.execute(
        f"CREATE OR REPLACE TABLE {quote_sql_identifier(TRANSLATIONS_TABLE)} "
        "(source_system VARCHAR, source_code VARCHAR, concept_id VARCHAR)"
    )
    con.executemany(
        f"INSERT INTO {quote_sql_identifier(TRANSLATIONS_TABLE)} VALUES (?, ?, ?)",
        [(system, code, concept) for (system, code), concept in sorted(resolved.items())],
    )
    translated = sum(1 for concept in resolved.values() if concept != "0")
    return {"codes": len(resolved), "translated": translated, "unmapped": len(resolved) - translated}


def prepare(con, resources: List[Dict[str, Any]], document: Dict[str, Any]) -> Dict[str, int]:
    """Stage the resources and resolve this data's concept map — the two things the app does first."""
    stage(con, resources)
    return translate_into(con, resources, document["source"])
