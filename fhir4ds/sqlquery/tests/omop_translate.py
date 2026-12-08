"""Staging + concept-map translation for the OMOP test modules (ONE implementation).

The apps collect the codes their data carries, translate them against the terminology server
(``ConceptMap/$translate``, 500 per request) and insert the answers as ONE FHIR ``ConceptMap`` resource
(id ``athena-crosswalk``) into the same ``resources`` table every other resource lives in; the ``concept_map``
View flattens it and every OMOP Query joins that. These helpers do exactly that on desktop DuckDB, so the
row tests exercise the same resource the browser stages — and a test that could not translate SKIPS, saying
why, instead of asserting concept ids that were never resolved.
"""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.request
from typing import Any, Dict, List, Tuple

import pytest

from ...viewdef.utils import quote_sql_identifier

BATCH = 500
# The id of the ONE ConceptMap resource the app inserts (the Views filter on it).
CONCEPT_MAP_RESOURCE_ID = "athena-crosswalk"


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


def translate_answers(
    resources: List[Dict[str, Any]], source: Dict[str, Any]
) -> Tuple[Dict[tuple, str], Dict[str, int]]:
    """The server's answer for these resources' codes: ``{(system, code): concept id}`` and a report.

    The reading rules are the app's (``web/shared/compose/conceptMap.ts``), because this helper stands in
    for it. A stated "no correspondence" (a ``result: false`` answer, a ``match`` whose equivalence is
    ``unmatched``/``disjoint`` — R4 4.10.15.1 says ``result`` "can only be true if at least one returned
    match has an equivalence which is not unmatched or disjoint" — and a per-entry 4xx the server labels
    ``processing``) is NOT in the answer: the map holds mappings, and a fabricated concept id ``0`` would put
    a target in the resource the server never gave (measured 2026-12-06 for a source system no vocabulary
    covers). A FAILED answer is not one of those and RAISES (v0.0.28 QA-17-001): a 5xx, a 429, a 4xx that
    refuses the request, an entry that reports nothing at all, and a response whose entries cannot be paired
    with the batch. One transient response must never become an all-zero map.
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
            concept = _concept_id_of(entry, source["target_system"], source["concept_map"])
            if concept:
                resolved[(system, code)] = concept

    translated = len(resolved)
    return resolved, {"codes": len(codes), "translated": translated, "unmapped": len(codes) - translated}


def crosswalk_resource(source: Dict[str, Any], resolved: Dict[tuple, str]) -> Dict[str, Any]:
    """The ``athena-crosswalk`` ConceptMap: one ``group`` per source system, sorted and deterministic.

    The shape ``web/shared/compose/conceptMap.ts::conceptMapResource`` writes: ``group.source`` is the source
    system, ``group.target`` the target system, one ``element`` per mapped code with its target code and the
    equivalence the server answered (``equivalent`` — the operation's own default when a match states none).
    DETERMINISTIC by construction, because the browser stages it on every load and a byte-unstable resource
    would make every load look like a change. An UNMAPPED code is absent, so its system may contribute no
    group at all.
    """
    by_system: Dict[str, List[Dict[str, Any]]] = {}
    for (system, code), concept in sorted(resolved.items()):
        by_system.setdefault(system, []).append(
            {"code": code, "target": [{"code": concept, "equivalence": "equivalent"}]}
        )
    return {
        "resourceType": "ConceptMap",
        "id": CONCEPT_MAP_RESOURCE_ID,
        "status": "active",
        "version": source["release"],
        "meta": {"source": source["endpoint"]},
        "group": [
            {"source": system, "target": source["target_system"], "element": by_system[system]}
            for system in sorted(by_system)
        ],
    }


def without_concept_maps(resources: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The resources minus any ConceptMap — what the app stages (`withoutConceptMapResources`).

    A ConceptMap in the data is neither the map (that one is built) nor clinical evidence, and its
    ``element``/``target`` pairs would otherwise be collected as codes to translate.
    """
    return [resource for resource in resources if resource.get("resourceType") != "ConceptMap"]


def resolve_map(
    resources: List[Dict[str, Any]], document: Dict[str, Any]
) -> Tuple[Dict[str, Any], Dict[str, int]]:
    """The ``athena-crosswalk`` ConceptMap for these resources, and what the resolution did.

    Separated from :func:`prepare` because a caller whose source table is already staged (a ViewDefinition
    over ``resources``) needs the RESOURCE, not a second copy of the data.
    """
    data = without_concept_maps(resources)
    resolved, report = translate_answers(data, document["source"])
    return crosswalk_resource(document["source"], resolved), report


def prepare(con, resources: List[Dict[str, Any]], document: Dict[str, Any]) -> Dict[str, int]:
    """Stage the resources and the resolved map — the two things the app does before a Query runs.

    The map is a RESOURCE (owner, 2026-12-07), so this stages ``athena-crosswalk`` beside the data instead
    of materialising a table: ``resources`` then holds exactly one ConceptMap, and it is the resolved map.
    """
    resource, report = resolve_map(resources, document)
    stage(con, [*without_concept_maps(resources), resource])
    return report
