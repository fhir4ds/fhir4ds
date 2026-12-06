"""Staging + concept-map translation for the OMOP test modules (ONE implementation).

The apps collect the codes their data carries, translate them against the terminology server
(``ConceptMap/$translate``, 500 per request) and materialise ``concept_map_translations``; every OMOP Query
then joins that small table. These helpers do exactly that on desktop DuckDB, so the row tests exercise the
same table the browser builds — and a test that could not translate SKIPS, saying why, instead of asserting
concept ids that were never resolved.
"""

from __future__ import annotations

import json
import re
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


_ANSWER_ISSUE_CODES = frozenset({"processing"})


def _answer_issue(entry: Dict[str, Any]) -> Dict[str, Any]:
    """The first issue an entry reports (its own OperationOutcome, else its ``response.outcome``)."""
    outcome = (entry.get("response") or {}).get("outcome") or {}
    issues = outcome.get("issue") or []
    if issues:
        return issues[0] or {}
    issues = (entry.get("resource") or {}).get("issue") or []
    return (issues[0] if issues else None) or {}


def _entry_status(entry: Dict[str, Any]) -> int | None:
    """The HTTP status one batch-response entry reports (``"200"`` and ``"200 OK"`` both read as 200)."""
    status = (entry.get("response") or {}).get("status")
    if not isinstance(status, str):
        return None
    match = re.match(r"^(\d{3})(?:\b|$)", status.strip())
    return int(match.group(1)) if match else None


def _same_concept_map(candidate: str, declared: str) -> bool:
    """Is ``candidate`` the concept map ``declared``, ignoring a ``|version`` suffix and a trailing slash?"""

    def canonical(value: str) -> str:
        return re.sub(r"\|.*$", "", value.strip()).rstrip("/")

    return canonical(candidate) == canonical(declared)


def _match_source_map(parts: List[Dict[str, Any]]) -> str | None:
    """The concept map a ``match`` says it came from (``match.source``, 0..1), or None.

    Only a URI/string source can contradict the map that was asked for: the pinned server puts the match's
    SOURCE CODING under the same part name as a ``valueCoding`` (measured 2026-12-06), which names the code
    that was asked about, not a map.
    """
    for part in parts:
        if part.get("name") != "source":
            continue
        for key in ("valueUri", "valueString"):
            value = part.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return None


def _concept_id_of(
    entry: Dict[str, Any],
    target_system: str,
    concept_map: str | None = None,
) -> str | None:
    """The concept id one batch-response entry carries, or None when it ANSWERS "no correspondence".

    Mirrors ``readEntry``/``conceptIdOf`` in ``web/shared/compose/conceptMap.ts``:

    * an ANSWER is a 2xx entry that states something about the code (a match in ``target_system``, a
      ``result: false``, an ``unmatched``/``disjoint`` match), or a 4xx whose OperationOutcome is labelled
      ``processing`` — the pinned server's shape for a source system no vocabulary covers;
    * a match whose ``equivalence`` is ``unmatched``/``disjoint`` is skipped rather than read as a concept
      id, so a real match later in the same entry still wins; so is a match the server attributes to a
      DIFFERENT concept map via ``match.source`` (``concept_map`` unknown ⇒ no source filtering);
    * everything else is a FAILURE, not "no correspondence" (v0.0.28 QA-17-001): a 5xx, a 429, a 4xx that
      refuses the request (``invalid``/``forbidden``/unlabelled), an entry with no readable status, and a
      2xx that carries neither ``result`` nor ``match``. Raising keeps one transient response from
      becoming a table of zeros — the app throws its own typed ``ConceptTranslationError`` for these.
    """
    status = _entry_status(entry)
    if status is None:
        raise AssertionError(
            f"a $translate entry reports no readable per-entry status ({entry.get('response')!r}); "
            "a failed answer is not 'no correspondence'"
        )
    parameters = (entry.get("resource") or {}).get("parameter") or []
    if status < 200 or status >= 300:
        issue = _answer_issue(entry)
        if 400 <= status < 500 and str(issue.get("code") or "").strip().lower() in _ANSWER_ISSUE_CODES:
            return None
        detail = f"{status} {issue.get('code') or ''}".strip()
        diagnostics = issue.get("diagnostics")
        if isinstance(diagnostics, str) and diagnostics:
            detail = f"{detail}: {diagnostics}"
        raise AssertionError(
            f"a $translate entry was not answered ({detail}); a failed answer is not 'no correspondence', "
            "so this data's map is unknown"
        )
    if not any(
        parameter.get("name") == "match"
        or (parameter.get("name") == "result" and isinstance(parameter.get("valueBoolean"), bool))
        for parameter in parameters
    ):
        raise AssertionError(
            f"a $translate entry answered {status} with neither a result nor a match; that states nothing "
            "about the code, so it is not 'no correspondence'"
        )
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
        source = _match_source_map(parts)
        if source is not None and concept_map is not None and not _same_concept_map(source, concept_map):
            continue
        for part in parts:
            coding = part.get("valueCoding") or {}
            if part.get("name") == "concept" and coding.get("system") == target_system:
                return coding.get("code") or None
    return None


def translate_into(con, resources: List[Dict[str, Any]], source: Dict[str, Any]) -> Dict[str, int]:
    """Materialise ``concept_map_translations`` from a REAL ``$translate`` run over these resources.

    The reading rules are the app's (``web/shared/compose/conceptMap.ts``), because this helper stands in
    for it. A stated "no correspondence" is concept id ``0``: a ``result: false`` answer, a ``match`` whose
    ``equivalence`` is ``unmatched``/``disjoint`` (R4 4.10.15.1 says ``result`` "can only be true if at
    least one returned match has an equivalence which is not unmatched or disjoint", so such a match is a
    note that a mapping is excluded, never a concept id — v0.0.28 QA-13-001), and a per-entry 4xx the server
    labels ``processing`` (a source system no vocabulary covers, measured 2026-12-06). A FAILED answer is
    not one of those and RAISES (v0.0.28 QA-17-001): a 5xx, a 429, a 4xx that refuses the request, an entry
    that reports nothing at all, and a response whose entries cannot be paired with the batch. One
    transient response must never become a table of zeros.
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
            resolved[(system, code)] = _concept_id_of(entry, source["target_system"], source["concept_map"]) or "0"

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
