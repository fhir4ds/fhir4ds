#!/usr/bin/env python3
"""Build the Cleanroom's OMOP example workspace (``public/examples/omop-workspace.zip``).

The owner (2026-12-04): "can we add all of the omop views/queries (and athena
data) into cql cleanroom making one of the omop tables the default?" So this
script writes ONE bundled example that holds the WHOLE OMOP mapping — every
ViewDefinition in the wheel source ``fhir4ds/viewdef/resources/omop`` and every
SQLQuery the manifest names — as the Views and Queries of the workspace's one
canvas, over the data it declares.

What the zip holds (a MADiE-layout package, the shape ``lib/madiePackage.ts``
reads):

    resources/extras/compose.json   {"document": <v3 composition>, "activeNode": "drug_exposure",
                                     "remoteData": [<NDJSON urls>]}
    omop-example.md                 what the example is and what it needs (never read by the app)

**NO DATA IS BUNDLED** (owner, 2026-12-04: "we want it to work like the viewing
room and get the data from the hf repo … we can't bundle the data in the wasm
because it will be on our site"). The example declares the SAME three NDJSON
files the viewing room's OMOP samples read, from the SAME public Hugging Face
dataset (``OMOP_DATA_BASE`` below, checked against that app's
``src/lib/samples.ts`` by ``fhir4ds/sqlquery/tests/test_omop_cleanroom_example.py``),
and the app fetches them at load time (``lib/remoteDataset.ts``). ~10 MB of FHIR
resources would otherwise ride in the app bundle that fhir4ds.com serves.

The concept map is the terminology demo server's, and it is DATA now (owner, 2026-12-07): the app
translates THIS dataset's codes against it (`ConceptMap/$translate`) and inserts them into the SAME
`resources` table every other resource lives in, as ONE `ConceptMap` with id `athena-crosswalk`. The
`concept_map` VIEW flattens that resource (`group` → `element` → `target[].code`) and the
`athena_concept_map` Query reads the View. No Parquet file, no URL in any SQL, no session table, and no
`concept_map_translations` table anywhere.

**The demo is a DELIBERATELY DIVERGENT COPY of the wheel's OMOP mapping** (owner, 2026-12-07). The
shipped ``fhir4ds/viewdef/resources/omop`` mapping is untouched and stays the package's; this generator
rewrites it for the browser demo so that:

* a **View carries no vocabulary knowledge** — every ``%*_uri`` constant and every OMOP
  type-concept constant is gone from the 13 source Views. ``source_code``/``source_system`` are the
  resource's **first coding** (no ``system = …`` matching), and a drug source View additionally exposes
  ``medication_reference``, the referenced Medication's id (empty when the resource carries an inline
  CodeableConcept);
* the **vocabularies live in the Query** — the ``athena_concept_map`` Query owns the
  system → ``vocabulary_id`` CASE, and each OMOP Query names its own ``*_type_concept_id``
  (``32810``, the EHR record family; the drug types stay per source, as a CASE over ``src``);
* the **map is read through a View** — ``concept_map`` over the ``athena-crosswalk`` ConceptMap.

Deliberate divergence is stated here rather than achieved by editing the wheel source: one is the
package's mapping, the other is this example's.

Labels are TABLE NAMES, because a label is the table name a Query reads:
``person_source``, ``visit_occurrence_source``, …, the manifest's ``sql_queries``
keys (``person``, ``drug_exposure``, …) for the Queries, ``medication`` and ``concept_map``
for the two Views this generator writes, and ``athena_concept_map``
for the Query that projects the map (the owner's name for it).
``omop.<name>`` in a Library's SQL is rewritten to ``"<name>"`` — including
``omop.omop_conceptmap`` → ``"athena_concept_map"`` — and a reference to a table
this generator produces no node for is a REFUSAL, never a smaller example.

The default node is ``drug_exposure`` — the workspace's ``activeNode``, part of
the example itself, not a special case in the app.

The server release is PINNED in the viewing room's pin file
(``web/viewing-room/scripts/omop_concept_map_pin.json`` — ONE pin for both apps,
so the two apps cannot pin different releases). It travels in the document's
``source`` declaration (endpoint, release, operation, vocabulary map) as machine
provenance: the cache key includes it, so a new release re-asks the server. No
map data is committed, shipped in the package or placed under ``public/``.

Usage (from ``web/cql-cleanroom``)::

    python3 scripts/build_omop_example.py                    # write (offline, from the pin)
    python3 scripts/build_omop_example.py --check            # exit 1 on drift OR a new server release
    python3 scripts/build_omop_example.py --check --offline  # exit 1 on drift only (no network)
    python3 scripts/build_omop_example.py --update-pin       # fetch the descriptor, re-pin, write

``--check`` rebuilds the zip in memory and compares BYTES (the zip is written
with fixed timestamps, so an unchanged example is byte-identical), then asks the
server's descriptor for its current release: a release other than the pinned one
is exit 1 too (release prep re-pins deliberately with ``--update-pin``, it never
drifts). A server that cannot be reached is exit 3 — a check that could not look
is not a passed check.

No third-party import; nothing is imported from ``fhir4ds`` (the two name rules
of ``fhir4ds.viewdef.runner`` are re-implemented below, so regenerating the
example never depends on the package being importable). The concept-map Query
body is the same algorithm as the viewing room's
``scripts/build_omop_compose_samples.py``; ``fhir4ds/sqlquery/tests/
test_omop_cleanroom_example.py`` pins that the two write the SAME body.
"""

from __future__ import annotations

import base64
import json
import re
import sys
import urllib.error
import urllib.request
import zipfile
from io import BytesIO
from pathlib import Path
from typing import Any, NamedTuple

HERE = Path(__file__).resolve().parent
# <repo>/web/cql-cleanroom/scripts -> <repo>
REPO = HERE.parents[2]
OMOP = REPO / "fhir4ds" / "viewdef" / "resources" / "omop"
EXAMPLE_NAME = "omop-workspace"
OUT = HERE.parents[0] / "public" / "examples" / f"{EXAMPLE_NAME}.zip"
# The public Hugging Face dataset the viewing room's OMOP samples read (web/viewing-room/src/lib/samples.ts
# OMOP_DATA_BASE + the per-sample `remoteResources` names). Declared here, never downloaded: the browser fetches
# these at load time. One base and three names, copied from that file and checked against it by the pytest, so
# the two apps cannot drift.
OMOP_DATA_BASE = "https://huggingface.co/datasets/fhir4ds/omop-demo/resolve/main"
OMOP_DATA_FILES = (
    "patient-resources.ndjson",
    "encounter-resources.ndjson",
    "medication-resources.ndjson",
)
# R23: ONE pin for both apps (the viewing room writes it, this script reads and can re-pin it).
PIN = REPO / "web" / "viewing-room" / "scripts" / "omop_concept_map_pin.json"
DESCRIPTOR_URL = "https://fhir4ds-terminology-demo-server.hf.space/athena/concept-map"
# The terminology server's FHIR base URL (the `$translate` batches are posted to `<endpoint>/fhir`).
TERMINOLOGY_ENDPOINT = "https://fhir4ds-terminology-demo-server.hf.space"
CONCEPT_TRANSLATE_OPERATION = "ConceptMap/$translate"
ATHENA_CONCEPT_MAP = "urn:medterm4ds:athena-conceptmap"
ATHENA_TARGET_SYSTEM = "urn:athena:concept-id"
# The View over the resolved ConceptMap resource (the map is DATA now, owner 2026-12-07) and the Query
# that projects it into the shape the OMOP Queries join.
CONCEPT_MAP_VIEW = "concept_map"
# The id of the ONE ConceptMap resource the app inserts into `resources` (the published contract:
# `web/shared/compose/conceptMap.ts::CONCEPT_MAP_RESOURCE_ID`). The View filters on it, so a ConceptMap a
# dataset happens to carry can never leak into the map.
CROSSWALK_RESOURCE_ID = "athena-crosswalk"
# The View over `Medication` resources: a drug source may reference one instead of naming its code inline.
MEDICATION_VIEW = "medication"
# The two Views this generator writes itself: the wheel's mapping has no counterpart for either.
SYNTHETIC_VIEWS: tuple[str, ...] = (MEDICATION_VIEW, CONCEPT_MAP_VIEW)
CONCEPTMAP_TABLE = "athena_concept_map"
# The column the flattened map holds a code's system in.
SERVER_SYSTEM = "source_system"
# The manifest's own name for the concept-map table; every dependent SQL still reads it.
MANIFEST_CONCEPTMAP_TABLE = "omop_conceptmap"
CONCEPTMAP_STEM = "conceptmap-view"
# The node the example OPENS on (the owner's "making one of the omop tables the default").
DEFAULT_NODE = "drug_exposure"
SQL_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")
# A table the SQL reads, as today's manifest path wrote it: `omop.<name>`, optionally quoted.
QUALIFIED = re.compile(r"\bomop\s*\.\s*\"?([A-Za-z_][A-Za-z0-9_]*)\"?", re.IGNORECASE)
# Fixed zip metadata: two runs of an unchanged example must be BYTE-identical (`--check` compares bytes).
ZIP_DATE_TIME = (1980, 1, 1, 0, 0, 0)
ZIP_MODE = 0o644 << 16
MAX_EXAMPLE_BYTES = 8 * 1024 * 1024


def _stem_table_name(stem: str) -> str:
    """``fhir4ds.viewdef.runner._stem_table_name``: ``person-source-view`` -> ``person_source``."""
    return stem.replace("-view", "").replace("-", "_").replace(".", "_")


def _view_json(stem: str) -> dict:
    return json.loads((OMOP / f"{stem}.json").read_text(encoding="utf-8"))


def _manifest() -> dict:
    return json.loads((OMOP / "manifest.json").read_text(encoding="utf-8"))


def _refuse_what_has_no_node(manifest: dict) -> None:
    """Refuse a manifest this generator has no node design for (same guard as the viewing room's)."""
    for key in ("unions", "projections"):
        declared = manifest.get(key) or {}
        if declared:
            raise SystemExit(
                f"build_omop_example: the OMOP manifest declares {key} ({', '.join(sorted(declared))}); "
                "a union/a projection has no View or Query node yet. Extend this generator before regenerating the example."
            )
    joins = sorted(stem for stem in manifest["views"] if _view_json(stem).get("joins"))
    if joins:
        raise SystemExit(
            "build_omop_example: these OMOP views declare a join "
            f"({', '.join(joins)}); a Join.view has no View node yet. Extend this generator first."
        )


def _library(name: str) -> tuple[str, str]:
    """The Library ``sqlqueries/<name>``: (title, the SQL its duckdb content carries — decoded)."""
    path = OMOP / "sqlqueries" / (name if name.endswith(".json") else f"{name}.json")
    library = json.loads(path.read_text(encoding="utf-8"))
    entries = [
        c for c in library["content"] if c.get("contentType", "").startswith("application/sql")
    ]
    if not entries:
        raise SystemExit(f"build_omop_example: {name} carries no application/sql content")
    duckdb = [c for c in entries if "dialect=duckdb" in c.get("contentType", "")]
    sql = base64.b64decode((duckdb or entries)[0]["data"]).decode("utf-8")
    return str(library.get("title") or library["id"]), sql


def _tables(manifest: dict) -> dict[str, str]:
    """Every table the DEMO produces: table name -> the view stem it comes from.

    The wheel's ``conceptmap-view`` is NOT one of them. It flattened whatever ConceptMaps a dataset
    carried (a View that could only ever answer rows about a snapshot this example does not ship); the
    map is now the one resolved resource, read through ``concept_map``. ``medication`` and
    ``concept_map`` are the two Views this generator writes itself — the wheel's mapping has no
    counterpart for either, because the wheel's mapping may not see a medication by reference or a map
    as data.
    """
    tables: dict[str, str] = {}
    for stem in manifest["views"]:
        if stem != CONCEPTMAP_STEM:
            tables[_stem_table_name(stem)] = stem
    for table, stem in (manifest.get("materialize") or {}).items():
        if stem not in manifest["views"]:
            raise SystemExit(f"build_omop_example: materialize names an unknown view stem {stem!r}")
        if stem != CONCEPTMAP_STEM:
            tables[table] = stem
    for stem in SYNTHETIC_VIEWS:
        tables[stem] = stem
    # The manifest's own name for the map table: its SQL reads `omop.omop_conceptmap`, and that resolves to
    # the `concept_map` VIEW — then `node_labels` renames the label to the QUERY that projects it, which is
    # what a dependent Query joins (vocabulary_id and all).
    tables[MANIFEST_CONCEPTMAP_TABLE] = CONCEPT_MAP_VIEW
    return tables


def _labels(manifest: dict, tables: dict[str, str]) -> tuple[dict[str, str], dict[str, str]]:
    """The label of every table, and of every view stem.

    A label is the TABLE NAME a Query reads: the MATERIALIZE name where the manifest overrides one
    (``drug_exposure__medication_request``, not ``drug_exposure_medication_request_source``), the stems
    own table name otherwise. The map's Query is ``athena_concept_map`` and reads the ``concept_map``
    View, so that View keeps its own name and no table is renamed — one name, everywhere.
    """
    label_by_stem: dict[str, str] = {
        stem: _stem_table_name(stem) for stem in manifest["views"] if stem != CONCEPTMAP_STEM
    }
    for table, stem in (manifest.get("materialize") or {}).items():
        if stem != CONCEPTMAP_STEM:
            label_by_stem[stem] = table
    for stem in SYNTHETIC_VIEWS:
        label_by_stem[stem] = stem
    label_by_table = {table: label_by_stem[stem] for table, stem in tables.items()}
    return label_by_table, label_by_stem


# --------------------------------------------------------------------------------------------------
# Per-table concept-map reads (owner, 2026-12-04: "read only the code systems that table can use")
# --------------------------------------------------------------------------------------------------
#
# Every OMOP Query joins the concept map on (code, system). A table can only ever match the systems its
# own source column can hold, so each join gets a SYSTEM filter — never a code filter: any code within
# those systems still resolves dynamically, from the map.
#
# WHERE THE SETS COME FROM. They used to be DERIVED: the literal the join names, plus the systems the
# source View's own `%<name>_uri` constants preferred, plus the systems its fallback could emit. The
# Views carry no vocabulary knowledge any more (owner, 2026-12-07 — `source_system` is the resource's
# FIRST coding), so no View names a system and a derivation has nothing left to read. The sets are
# therefore written down per table, per join (in join order), and they are the MEASURED value of that
# derivation on the dataset the example declares — kept verbatim so the shipped SQL and its numbers do
# not move (measured 2026-12-04 on the three declared NDJSON files, 2823 resources):
#   Encounter.class.system             -> http://terminology.hl7.org/CodeSystem/v3-ActCode (1284/1284)
#   MedicationRequest.medication       -> http://www.nlm.nih.gov/research/umls/rxnorm    (1143/1143)
#   Immunization.vaccineCode.system    -> http://hl7.org/fhir/sid/cvx                     (318/318)
#   the dataset's ConceptMaps source   -> administrative-gender, v3-ActCode, condition-category,
#                                         rxnorm, cvx
#   Condition / Procedure / Observation / DeviceUsage: no resource of that type is in the data, so their
#   sets are the code systems the wheel's Views named for those columns.
#
# A join that names its system as a literal (`person`: gender is a primitive, so the join names
# administrative-gender itself) needs no entry here and gets no filter — writing the same condition
# twice would be noise.
#
# The filter is a SUPERSET of what the mapping resolved, and it is exact for the shipped data: a code in
# a system that is NOT listed is not searched (its concept id falls back to 0) while the ROW COUNT never
# changes — every join is a LEFT JOIN. First-coding does not change that trade-off; it only means the
# measured sets, not the Views, are the authority. Re-measure when the dataset changes.
TABLE_CODE_SYSTEMS: dict[str, list[list[str]]] = {
    "visit_occurrence": [["http://terminology.hl7.org/CodeSystem/v3-ActCode"]],
    "condition_occurrence": [
        [
            "http://snomed.info/sct",
            "http://hl7.org/fhir/sid/icd-10-cm",
            "http://hl7.org/fhir/sid/icd-10",
        ],
        ["http://terminology.hl7.org/CodeSystem/condition-category"],
    ],
    "procedure_occurrence": [["http://snomed.info/sct", "http://www.ama-assn.org/go/cpt"]],
    "drug_exposure": [["http://www.nlm.nih.gov/research/umls/rxnorm", "http://hl7.org/fhir/sid/cvx"]],
    "measurement": [["http://loinc.org", "http://snomed.info/sct"]],
    "observation": [["http://loinc.org", "http://snomed.info/sct"]],
}
# The map join, in BOTH spellings: the manifest's own `LEFT JOIN omop.omop_conceptmap AS cm` and the
# labelled `LEFT JOIN "athena_concept_map" AS cm` the example ships. One join, before and after the
# label rewrite.
MAP_JOIN = re.compile(
    r"^\s*LEFT\s+JOIN\s+(?:omop\.(?P<manifest>"
    + MANIFEST_CONCEPTMAP_TABLE
    + r")|\"(?P<labelled>"
    + CONCEPTMAP_TABLE
    + r")\")\s+AS\s+([A-Za-z_][A-Za-z0-9_]*)\s*$",
    re.IGNORECASE,
)
ON_LINE = re.compile(r"^\s*(ON|AND)\s", re.IGNORECASE)
# `<alias>.source_system = '<uri>'` — the join names the system itself.
MAP_SYSTEM_LITERAL = re.compile(r"\b([A-Za-z_][A-Za-z0-9_]*)\.source_system\s*=\s*'([^']+)'")


class MapJoin(NamedTuple):
    """One concept-map join of a Query: the line it starts on and the ON clause under it."""

    line: int
    alias: str
    on_lines: list[int]
    on_sql: str
    literal: str | None


def _map_joins(sql: str) -> list[MapJoin]:
    """Every concept-map join of `sql`, in order, with its ON clause and the system literal it names."""
    lines = sql.splitlines()
    joins: list[MapJoin] = []
    for index, line in enumerate(lines):
        head = MAP_JOIN.match(line)
        if not head:
            continue
        alias = head.group(3)
        on_lines: list[int] = []
        for later in range(index + 1, len(lines)):
            if not ON_LINE.match(lines[later]):
                break
            on_lines.append(later)
        joined = "\n".join(lines[at] for at in on_lines)
        literal = next(
            (m.group(2) for m in MAP_SYSTEM_LITERAL.finditer(joined) if m.group(1) == alias), None
        )
        joins.append(MapJoin(index, alias, on_lines, joined, literal))
    return joins


def concept_map_system_sets(sql: str, what: str) -> dict[str, list[str]]:
    """For each concept-map join in `sql`, the code systems that join can match — `{alias: [system, …]}`.

    Empty (no map join) for a table that reads no concept. A join that names its own system literal keeps
    that one, and consumes no entry of `TABLE_CODE_SYSTEMS` — its filter is already in the SQL. A table
    whose joins do not match its entry is a REFUSAL: a silent whole-map read (or a filter nobody wrote) is
    exactly what the table replaced.
    """
    joins = _map_joins(sql)
    needed = list(TABLE_CODE_SYSTEMS.get(what, []))
    sets: dict[str, list[str]] = {}
    for join in joins:
        if join.literal is not None:
            sets[join.alias] = [join.literal]
            continue
        if not needed:
            raise SystemExit(
                f"build_omop_example: {what} joins {CONCEPTMAP_TABLE} as {join.alias!r}, but TABLE_CODE_SYSTEMS "
                f"names no systems left for it: {join.on_sql.strip()!r}. Measure the column and add its code "
                "systems there — never fall back to the whole map silently."
            )
        sets[join.alias] = needed.pop(0)
    if needed:
        raise SystemExit(
            f"build_omop_example: TABLE_CODE_SYSTEMS names {len(needed)} concept-map join(s) of {what} that its SQL "
            f"does not have (joins: {[join.alias for join in joins]}); the table and the query disagree"
        )
    return sets


def apply_concept_map_system_filters(sql: str, sets: dict[str, list[str]]) -> str:
    """`sql` with `AND <alias>.source_system IN (…)` appended to each concept-map join's ON clause.

    A SYSTEM filter, never a code filter: every code in those systems still resolves dynamically. A join
    that already names its system as a literal (`person` does) keeps that equality and gains nothing —
    writing the same condition twice would be noise, not a filter.
    """
    if not sets:
        return sql
    lines = sql.splitlines()
    inserts: dict[int, list[str]] = {}
    for join in _map_joins(sql):
        systems = sets.get(join.alias)
        if not systems or join.literal is not None:
            continue
        if not join.on_lines:
            raise SystemExit(
                f"build_omop_example: the concept-map join as {join.alias!r} has no ON clause this generator can read"
            )
        inserts[max(join.on_lines)] = _system_filter_lines(systems, join.alias)
    out: list[str] = []
    for index, line in enumerate(lines):
        out.append(line)
        if index in inserts:
            out.extend(inserts[index])
    return "\n".join(out)


def _system_filter_lines(systems: list[str], alias: str) -> list[str]:
    listed = ", ".join(_sql_literal(system) for system in systems)
    return [f"      AND {alias}.source_system IN ({listed})"]


def _read_tables(sql: str, tables: dict[str, str], what: str) -> list[str]:
    """The tables the SQL reads, in order of first use; each must be a table the example holds a node for."""
    read: list[str] = []
    for match in QUALIFIED.finditer(sql):
        name = match.group(1)
        if name not in tables:
            raise SystemExit(
                f"build_omop_example: {what} reads omop.{name}, which the mapping does not produce "
                f"(produced: {', '.join(sorted(tables))})."
            )
        if name not in read:
            read.append(name)
    return read


# --------------------------------------------------------------------------------------------------
# The demo's Views: the wheel's 13, rewritten, plus the two this example writes itself
# --------------------------------------------------------------------------------------------------
#
# The divergence doctrine is the module docstring's: the wheel's mapping stays the package's mapping, and
# every View this example ships carries NO vocabulary fact — no `%*_uri`, no `%rx_*`/`%ehr_type_concept`.
#
# The resource element a source View takes its code from: `source_code`/`source_system` are that element's
# FIRST coding (owner, 2026-12-07), so nothing matches on a system any more. `visit_occurrence` is absent
# because `Encounter.class` IS a Coding — its View already reads it first and only; `Person.gender` is
# absent because it is a primitive with no coding object at all (the `person` Query names that system).
FIRST_CODING_ELEMENT: dict[str, str] = {
    "condition-occurrence-source-view": "code",
    "measurement-source-view": "code",
    "observation-source-view": "code",
    "procedure-occurrence-source-view": "code",
    "drug-exposure-medication-request-source-view": "medication.ofType(CodeableConcept)",
    "drug-exposure-medication-statement-source-view": "medication.ofType(CodeableConcept)",
    "drug-exposure-medication-administration-source-view": "medication.ofType(CodeableConcept)",
    "drug-exposure-medication-dispense-source-view": "medication.ofType(CodeableConcept)",
    "drug-exposure-immunization-source-view": "vaccineCode",
}
# The Views whose resource may carry its drug by REFERENCE instead of inline: they expose the reference, so
# the `drug_exposure` Query can read the code off the `medication` View (empty for an inline
# CodeableConcept, which is why the Query COALESCEs). ALL FIVE drug Views carry the column, because
# `drug_exposure` unions them with `SELECT *` — a positional UNION ALL needs one column list. An
# `Immunization` has no medication reference at all, so its column is an honest NULL (the same typed-null
# idiom the wheel's own Views use for a column OMOP requires and FHIR does not carry).
MEDICATION_REFERENCE: dict[str, str] = {
    "drug-exposure-medication-request-source-view": "medication.ofType(Reference).reference",
    "drug-exposure-medication-statement-source-view": "medication.ofType(Reference).reference",
    "drug-exposure-medication-administration-source-view": "medication.ofType(Reference).reference",
    "drug-exposure-medication-dispense-source-view": "medication.ofType(Reference).reference",
    "drug-exposure-immunization-source-view": "iif(0 = 1, '', null)",
}


def _refuse_a_constant_reference(view: dict[str, Any], what: str) -> None:
    """A View of this demo must name no `%constant`: every vocabulary fact moved to the Query."""
    def walk(select: list[dict]) -> None:
        for item in select:
            for column in item.get("column") or []:
                named = re.findall(r"%([A-Za-z][A-Za-z0-9_]*)", str(column["path"]))
                if named:
                    raise SystemExit(
                        f"build_omop_example: {what} still names the constant(s) {named} in column "
                        f"{column['name']!r}; this example's Views carry no constant (see the module docstring)"
                    )
            walk(item.get("select") or [])

    walk(view["select"])


def _medication_view() -> dict[str, Any]:
    """`Medication` -> (id, its first coding): the code a drug source may point AT instead of carrying."""
    return {
        "name": MEDICATION_VIEW,
        "status": "draft",
        "resource": "Medication",
        "select": [
            {
                "column": [
                    {"name": "id", "path": "id", "type": "id"},
                    {"name": "source_code", "path": "code.coding.code.first()", "type": "string"},
                    {"name": "source_system", "path": "code.coding.system.first()", "type": "string"},
                ]
            }
        ],
    }


def _concept_map_view() -> dict[str, Any]:
    """The resolved Athena crosswalk, flattened: one row per (system, code, target concept id).

    `group` -> `element` -> `target[].code`, filtered to the ONE resource the app inserts (id
    `athena-crosswalk`), so a ConceptMap a dataset happens to carry cannot leak into the map. The filter has
    to sit on a select of its own: a `where` beside a `forEach` is evaluated against the ITERATED object.
    """
    return {
        "name": CONCEPT_MAP_VIEW,
        "status": "draft",
        "resource": "ConceptMap",
        "select": [
            {
                "where": [{"path": f"id = '{CROSSWALK_RESOURCE_ID}'"}],
                "select": [
                    {
                        "forEach": "group",
                        "column": [{"name": "source_system", "path": "source", "type": "string"}],
                        "select": [
                            {
                                "forEach": "element",
                                "column": [{"name": "source_code", "path": "code", "type": "string"}],
                                "select": [
                                    {
                                        "forEach": "target",
                                        "column": [
                                            {
                                                "name": "target_concept_id",
                                                "path": "code",
                                                "type": "string",
                                            }
                                        ],
                                    }
                                ],
                            }
                        ],
                    }
                ],
            }
        ],
    }


def demo_view(stem: str) -> dict[str, Any]:
    """The DEMO's ViewDefinition for a stem: the wheel's shape, with no vocabulary fact left in it."""
    if stem == MEDICATION_VIEW:
        return _medication_view()
    if stem == CONCEPT_MAP_VIEW:
        return _concept_map_view()
    view = _view_json(stem)
    view.pop("constant", None)
    element = FIRST_CODING_ELEMENT.get(stem)

    def rewrite(select: list[dict]) -> None:
        for item in select:
            columns = list(item.get("column") or [])
            item["column"] = []
            for column in columns:
                name = str(column["name"])
                if name.endswith("_type_concept_id"):
                    # The QUERY names a type concept now (32810, or the drug CASE over `src`): an OMOP
                    # constant in a View is exactly what this example removed.
                    continue
                if element and name in ("source_code", "source_system"):
                    leaf = "code" if name == "source_code" else "system"
                    column["path"] = f"{element}.coding.{leaf}.first()"
                elif element and name.endswith("_source_value") and "%" in str(column["path"]):
                    # ..._source_value carried the same iif chain; it is the same first coding.
                    column["path"] = f"{element}.coding.code.first()"
                item["column"].append(column)
                if name == "source_system" and stem in MEDICATION_REFERENCE:
                    item["column"].append(
                        {
                            "name": "medication_reference",
                            "path": MEDICATION_REFERENCE[stem],
                            "type": "string",
                        }
                    )
            rewrite(item.get("select") or [])

    rewrite(view["select"])
    _refuse_a_constant_reference(view, stem)
    return view


# --------------------------------------------------------------------------------------------------
# The data the example declares (fetched by the app, never bundled)
# --------------------------------------------------------------------------------------------------


def remote_data_urls() -> list[str]:
    """The NDJSON files the example's data lives in, in the order they are read.

    The SAME public dataset and the SAME three file names the viewing room's OMOP samples read. The app
    fetches them at load time; nothing large ships in this package or in the app bundle.
    """
    return [f"{OMOP_DATA_BASE}/{name}" for name in OMOP_DATA_FILES]


# --------------------------------------------------------------------------------------------------
# R23: the server concept map (same algorithm as web/viewing-room/scripts/build_omop_compose_samples.py)
# --------------------------------------------------------------------------------------------------


def load_pin() -> dict[str, Any]:
    """The pinned server release, validated. Written by either app's ``--update-pin``.

    The pin is the RELEASE and the vocabulary map — there is no file to pin any more (the app translates
    the codes the data carries instead of downloading a Parquet map), so a release that answers differently
    is the only thing that can move: it is in the cache key, and ``--check`` reports a new one.
    """
    if not PIN.is_file():
        raise SystemExit(
            f"build_omop_example: {PIN} is missing; run this script with --update-pin once"
        )
    pin = json.loads(PIN.read_text(encoding="utf-8"))
    problems: list[str] = []
    if pin.get("descriptor_url") != DESCRIPTOR_URL:
        problems.append(f"descriptor_url must be {DESCRIPTOR_URL}")
    for key in ("descriptor_url", "release"):
        if not isinstance(pin.get(key), str) or not pin[key]:
            problems.append(f"{key} must be a non-empty string")
    vocabularies = pin.get("vocabularies")
    if (
        not isinstance(vocabularies, dict)
        or not vocabularies
        or not all(
            isinstance(k, str) and k and isinstance(v, str) and v for k, v in vocabularies.items()
        )
    ):
        problems.append("vocabularies must be an object of vocabulary id -> system uri")
    if problems:
        raise SystemExit(f"build_omop_example: {PIN.name} is not valid: " + "; ".join(problems))
    return pin


def _unreachable(message: str) -> int:
    """Exit 3 — the server could not be asked (the reason goes to stderr, and the code is the code)."""
    print(f"build_omop_example: {message}", file=sys.stderr)
    return 3


def fetch_descriptor() -> dict[str, Any]:
    """The server's CURRENT descriptor (network). ``SystemExit(3)`` when the server cannot be reached."""
    try:
        request = urllib.request.Request(DESCRIPTOR_URL, headers={"Accept": "application/json"})
        with urllib.request.urlopen(request, timeout=30) as response:
            descriptor = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError) as err:
        raise SystemExit(
            _unreachable(
                f"the terminology demo server could not be reached at {DESCRIPTOR_URL} ({err}); the pinned release "
                "cannot be checked against the server. Re-run --check with --offline to compare the example with the "
                "pin alone, or --update-pin when the server is back."
            )
        ) from err
    for key in ("release", "vocabularies"):
        if key not in descriptor:
            raise SystemExit(
                f"build_omop_example: the descriptor at {DESCRIPTOR_URL} lacks {key!r}"
            )
    return descriptor


def update_pin() -> dict[str, Any]:
    """``--update-pin``: fetch the descriptor, write the SHARED pin (release + vocabulary map)."""
    descriptor = fetch_descriptor()
    release = str(descriptor["release"])
    pin = {
        "descriptor_url": DESCRIPTOR_URL,
        "release": release,
        "vocabularies": {
            str(k): str(v) for k, v in sorted((descriptor.get("vocabularies") or {}).items())
        },
    }
    PIN.write_text(json.dumps(pin, indent=2) + "\n", encoding="utf-8")
    print(
        f"pinned     {PIN.name}: release {pin['release']} ({len(pin['vocabularies'])} vocabularies)\n"
        "           NOTE: the pin is shared with web/viewing-room — run its build_omop_compose_samples.py too,\n"
        "           or its --check will report a new release."
    )
    return pin


def _check_server(pin: dict[str, Any]) -> int:
    """``--check`` against the live descriptor: 0 when it is the pinned release, 1 when it is not."""
    descriptor = fetch_descriptor()
    current = str(descriptor["release"])
    if current != pin["release"]:
        print(
            f"NEW RELEASE  the terminology demo server now serves release {current}; the example "
            f"pins {pin['release']}. Decide deliberately: "
            "scripts/build_omop_example.py --update-pin, then regenerate and re-run the tests.",
            file=sys.stderr,
        )
        return 1
    return 0


def _sql_literal(text: str) -> str:
    if "'" in text:
        raise SystemExit(
            f"build_omop_example: {text!r} contains a quote; it cannot be a SQL string literal here"
        )
    return f"'{text}'"


def _view_columns(select: list[dict], out: list[str]) -> list[str]:
    """A ViewDefinition's column names in RESULT order (its own columns first, then its nested selects)."""
    for item in select:
        if not isinstance(item, dict):
            raise SystemExit("build_omop_example: a View of this example has a non-object select item")
        for column in item.get("column") or []:
            out.append(str(column["name"]))
        _view_columns(item.get("select") or [], out)
    return out


# The vocabulary knowledge of this example — HERE, in the map's Query, and nowhere in a View (owner,
# 2026-12-07). These are exactly the pairs the wheel's ``conceptmap-view.json`` named in its
# ``iif(source = %<uri>, '<id>', …)`` chain, in its order, so the CASE this generator writes is the CASE
# it has always written; the difference is that it now lives in the Query instead of in a View's constants.
# The systems the DESCRIPTOR names and this rule does not (ATC, CVX, ICD10PCS, the ICD-9 pair) are added on
# top of it by ``vocabulary_expression``, ordered by vocabulary id, exactly as before.
VOCABULARY_RULE: tuple[tuple[str, str], ...] = (
    ("http://loinc.org", "LOINC"),
    ("http://snomed.info/sct", "SNOMED"),
    ("http://www.nlm.nih.gov/research/umls/rxnorm", "RxNorm"),
    ("http://hl7.org/fhir/sid/icd-10-cm", "ICD10CM"),
    ("http://hl7.org/fhir/sid/icd-10", "ICD10"),
    ("http://www.ama-assn.org/go/cpt", "CPT4"),
    ("urn:oid:2.16.840.1.113883.6.14", "HCPCS"),
    ("http://hl7.org/fhir/sid/ndc", "NDC"),
)


def vocabulary_expression(descriptor_vocabularies: dict[str, str], server_system: str) -> str:
    """``vocabulary_id``: this example's own rule first, then the vocabularies the descriptor names for
    systems the rule does not know, else the system itself (the rule's fallback)."""
    rule = list(VOCABULARY_RULE)
    rule.extend(
        (uri, label)
        for label, uri in sorted(descriptor_vocabularies.items())
        if uri not in {known for known, _ in rule}
    )
    whens = "\n".join(
        f"    WHEN {server_system} = {_sql_literal(uri)} THEN {_sql_literal(label)}"
        for uri, label in rule
    )
    return f"CASE\n{whens}\n    ELSE {server_system}\nEND"


# --------------------------------------------------------------------------------------------------
# The FHIR-vocabulary anchors: the OMOP concepts NO Athena source map can express
# --------------------------------------------------------------------------------------------------
#
# Every OMOP table joins the concept map on (code, system). Three of those joins are on **FHIR
# vocabularies**, not on a source code system: ``administrative-gender`` (person.gender_concept_id),
# ``v3-ActCode`` (visit_occurrence.visit_concept_id) and ``condition-category``
# (condition_occurrence.condition_type_concept_id). An OMOP *standard concept* for one of those codes is
# a vocabulary fact, not a source→concept mapping, so the terminology server refuses those systems
# outright (measured 2026-12-05, release 2026.11.16.1: every v3-ActCode, administrative-gender and
# condition-category code answers HTTP 400 "has no Athena vocabulary correspondence"; of the 79 codes in
# the OMOP example's data, exactly 8 are refused and 5 of them are these).
#
# So the map carries them itself, and the columns populate. The rows are NOT invented here: they are
# exactly what ``conceptmap-view.json`` yields for the ``fhir4ds-omop-supplements`` ConceptMap the OMOP
# example's data carries, which ``fhir4ds/sqlquery/tests/test_analytics_demo_example.py`` re-derives from
# the committed resource on every run — if either side moves, that test fails.
#
# Order per row: (source_system, concept_code, concept_id). ``vocabulary_id`` is the source system (the
# View's own fallback: it names no vocabulary for any of these three systems) and ``equivalence`` is the
# map's ``equivalent``.
FHIR_VOCABULARY_ANCHORS: tuple[tuple[str, str, str], ...] = (
    ("http://hl7.org/fhir/administrative-gender", "male", "8507"),
    ("http://hl7.org/fhir/administrative-gender", "female", "8532"),
    ("http://terminology.hl7.org/CodeSystem/v3-ActCode", "IMP", "9201"),
    ("http://terminology.hl7.org/CodeSystem/v3-ActCode", "AMB", "9202"),
    ("http://terminology.hl7.org/CodeSystem/v3-ActCode", "EMER", "9203"),
    ("http://terminology.hl7.org/CodeSystem/condition-category", "problem-list-item", "38000245"),
    ("http://terminology.hl7.org/CodeSystem/condition-category", "encounter-diagnosis", "43542353"),
)
ANCHOR_EQUIVALENCE = "equivalent"

# A code field that carries NO system of its own, and the vocabulary the OMOP mapping reads it as.
# ``person-source-view.json`` reads ``gender_source_value <- gender`` (a primitive ``code``: no coding
# object, so the generic walk cannot see a system for it) and the ``person`` Query names its system in
# the join (``cm.source_system = 'http://hl7.org/fhir/administrative-gender'``). Emitted into the
# document's ``source.code_paths``, so the app collects exactly what the mapping reads.
#
# Every other OMOP code column reads ``…coding.system``/``…coding.code`` — a coding OBJECT, which the
# walk finds by itself. ``Encounter.class`` is a ``Coding`` in R4, so ``visit_occurrence.source_system``
# carries its own system and needs no entry.
SYSTEMLESS_CODE_PATHS: tuple[dict[str, str], ...] = (
    {
        "resource": "Patient",
        "field": "gender",
        "system": "http://hl7.org/fhir/administrative-gender",
    },
)


def _anchors_cte(anchors: tuple[tuple[str, str, str], ...]) -> str:
    """The ``fhir_vocabulary`` CTE: the anchors as rows of the map's own shape."""
    values = ",\n".join(
        f"        ({_sql_literal(system)}, {_sql_literal(system)}, {_sql_literal(code)}, {_sql_literal(concept)})"
        for system, code, concept in anchors
    )
    return (
        "anchors AS (\n"
        "    SELECT * FROM (VALUES\n"
        f"{values}\n"
        "    ) AS a(vocabulary_id, source_system, concept_code, concept_id)\n"
        ")"
    )


def conceptmap_query_sql(
    pin: dict[str, Any],
    anchors: tuple[tuple[str, str, str], ...] = FHIR_VOCABULARY_ANCHORS,
) -> str:
    """The ``athena_concept_map`` Query body: the ``concept_map`` View, named, plus the anchors.

    ``concept_map`` is the View over the ConceptMap RESOURCE (id ``athena-crosswalk``) the app inserts into
    ``resources``: one row per ``(source_system, source_code, target concept id)`` the terminology server
    answered for THIS dataset. This node gives those rows the vocabulary the OMOP Queries read —
    ``vocabulary_id`` from this example's own rule — and adds the FHIR-vocabulary anchors, which WIN over
    the map's rows for those codes via the anti-join (an anchored code is a vocabulary fact the server
    refuses, and the anchor is the answer either way).

    The anchors are anti-joined against the map, so one code never answers twice: the dependent Queries are
    LEFT JOINs, and a duplicate map row would fan every one of them out (measured once at 25 patients → 50).

    What this Query exposes is a CONTRACT the other Queries join on — ``source_system``, ``concept_code``,
    ``concept_id``, ``vocabulary_id`` — so the columns are checked here rather than discovered in a broken
    run.
    """
    columns = _view_columns(_concept_map_view()["select"], [])
    expected = ["source_system", "source_code", "target_concept_id"]
    if sorted(columns) != sorted(expected):
        raise SystemExit(
            f"build_omop_example: the concept_map View has the columns {columns}; this Query reads "
            f"{expected} and the two are written together — fix whichever moved"
        )
    vocabulary = vocabulary_expression(pin["vocabularies"], SERVER_SYSTEM)
    # The map's shape: what the View gives, plus the two columns nobody supplies (an Athena translation
    # carries no display name, and every row it answers is an equivalence).
    tail = (
        "        CAST(NULL AS VARCHAR) AS concept_name,\n"
        f"        {_sql_literal(ANCHOR_EQUIVALENCE)} AS equivalence\n"
    )
    translated_arm = (
        "    SELECT\n"
        "        vocabulary_id,\n"
        "        source_system,\n"
        "        source_code AS concept_code,\n"
        "        concept_id,\n"
        + tail
        + "    FROM translated\n"
        + (
            "    ANTI JOIN anchors ON anchors.source_system = translated.source_system AND anchors.concept_code = translated.source_code\n"
            if anchors
            else ""
        )
    )
    anchor_arm = ""
    anchor_note = ""
    if anchors:
        anchor_arm = (
            "    UNION ALL\n"
            "    SELECT\n"
            "        vocabulary_id,\n"
            "        source_system,\n"
            "        concept_code,\n"
            "        concept_id,\n"
            + tail
            + "    FROM anchors AS f\n"
        )
        anchor_note = (
            f"-- plus {len(anchors)} FHIR-vocabulary anchors (gender, encounter class, condition category),\n"
            "-- which no Athena source-code map can express; they win over the map's rows for those codes.\n"
        )
    return (
        "-- athena_concept_map: the OMOP concept ids for the codes in THIS dataset, read from the\n"
        f"-- {CONCEPT_MAP_VIEW} View (the resolved ConceptMap resource `{CROSSWALK_RESOURCE_ID}` the app\n"
        f"-- inserts; the terminology server, {CONCEPT_TRANSLATE_OPERATION}, answered it for this data).\n"
        f"-- Generated by web/cql-cleanroom/scripts/build_omop_example.py (server release {pin['release']}).\n"
        + anchor_note
        + "WITH translated AS (\n"
        "SELECT\n"
        f"    {vocabulary} AS vocabulary_id,\n"
        "    source_system,\n"
        "    source_code,\n"
        "    target_concept_id AS concept_id\n"
        f'FROM "{CONCEPT_MAP_VIEW}"\n'
        ")"
        + (",\n" + _anchors_cte(anchors) if anchors else "")
        + "\n"
        # DISTINCT: the map is a LOOKUP, and a lookup must not answer twice for one code (a dependent Query
        # is a LEFT JOIN, so a second row duplicates the row it decorates).
        "SELECT DISTINCT\n"
        "    vocabulary_id,\n"
        "    source_system,\n"
        "    concept_code,\n"
        "    concept_id,\n"
        "    concept_name,\n"
        "    equivalence\n"
        "FROM (\n"
        + translated_arm
        + anchor_arm
        + ") AS m\n"
    )


# --------------------------------------------------------------------------------------------------
# The composition
# --------------------------------------------------------------------------------------------------


def _view_node(label: str, view: dict[str, Any]) -> dict[str, Any]:
    """A View node: a ViewDefinition of this example, labelled with its TABLE name.

    ``source: "dataset"`` is the Cleanroom's own statement (R31): a View says which table it reads, and this
    example reads the loaded FHIR resources — never the CQL's MeasureReports.
    """
    return {
        "kind": "view",
        "label": label,
        "resource": f"https://example.org/ViewDefinition/{label}",
        "source": "dataset",
        "viewDefinition": {**view, "name": label},
    }


def _query_node(label: str, sql: str, depends_on: list[str]) -> dict[str, Any]:
    return {
        "kind": "query",
        "label": label,
        "resource": f"https://example.org/SQLQuery/{label}",
        "sql": sql,
        "dependsOn": list(depends_on),
    }


def concept_source_declaration(pin: dict[str, Any]) -> dict[str, Any]:
    """The document's ``source``: machine provenance for the terminology server, never fetched by a node.

    Endpoint, server release, operation and the SERVER's vocabulary map are what a reader — or a script —
    needs to see WHERE a concept id came from. Plus the one code field the mapping reads without a system.

    There is no ``table`` key: the app inserts the answer as a ConceptMap RESOURCE (id
    ``athena-crosswalk``), which the ``concept_map`` View reads. A table name here would name nothing.

    ``vocabularies`` is the descriptor's own map (``vocabulary id -> system uri``) verbatim: it is the
    server's provenance, and the map Query's own CASE adds this example's rule for the systems the
    descriptor does not name (``CPT4``, and the HCPCS OID) on top of it.
    """
    return {
        "endpoint": TERMINOLOGY_ENDPOINT,
        "release": pin["release"],
        "operation": CONCEPT_TRANSLATE_OPERATION,
        "concept_map": ATHENA_CONCEPT_MAP,
        "target_system": ATHENA_TARGET_SYSTEM,
        "vocabularies": {str(k): str(v) for k, v in sorted(pin["vocabularies"].items())},
        "code_paths": [dict(path) for path in SYSTEMLESS_CODE_PATHS],
        "used_by": [CONCEPTMAP_TABLE],
    }


def node_labels(manifest: dict[str, Any]) -> tuple[dict[str, str], dict[str, str]]:
    """The label of every table and of every view stem, with the map's Query rename applied.

    The manifest's ``omop_conceptmap`` is a NODE named ``athena_concept_map`` (owner, 2026-12-05): every
    dependent Query's SQL names it, so the rewrite and the tests must both come from HERE. That node is the
    QUERY over the ``concept_map`` VIEW, so the View keeps its own name and the Query is the map.
    """
    tables = _tables(manifest)
    label_by_table, label_by_stem = _labels(manifest, tables)
    label_by_table[MANIFEST_CONCEPTMAP_TABLE] = CONCEPTMAP_TABLE
    return label_by_table, label_by_stem


# --------------------------------------------------------------------------------------------------
# The demo's Queries: the manifest's SQL, adjusted for the Views above
# --------------------------------------------------------------------------------------------------
#
# The type concepts are the QUERY's now (the Views carry no OMOP constant). `32810` is the EHR-record
# family the wheel's `%ehr_type_concept` carried, and each drug source keeps the value its own
# `%rx_prescription_written`/`%rx_dispensed`/`%rx_administered` had — as a CASE over the union's `src`,
# because the five drug Views are one table. `condition_occurrence` keeps its map-derived type concept
# untouched: its category join owns it, and that join is vocabulary, not a constant.
EHR_TYPE_CONCEPT = "32810"
# `COALESCE(TRY_CAST(x."<x>_type_concept_id" AS BIGINT), 0) AS "<x>_type_concept_id"` — the wheel's shape.
TYPE_CONCEPT_EXPRESSION = re.compile(
    r'COALESCE\(TRY_CAST\(x\."(?P<column>[a-z_]+_type_concept_id)" AS BIGINT\), 0\) AS "(?P=column)"'
)
DRUG_TYPE_CONCEPT_EXPRESSION = re.compile(
    r'COALESCE\(TRY_CAST\(u\."drug_type_concept_id" AS BIGINT\), 0\) AS "drug_type_concept_id"'
)
# Each drug source's type concept, exactly the value its View's constant carried.
DRUG_TYPE_CONCEPTS: tuple[tuple[str, str], ...] = (
    ("MedicationRequest", "38000177"),  # prescription written
    ("MedicationStatement", "38000175"),  # dispensed
    ("MedicationAdministration", "38000180"),  # administered
    ("MedicationDispense", "38000175"),  # dispensed
    ("Immunization", "38000180"),  # administered
)
# The drug Views' map join, in the manifest's spelling, replaced by one that also reads `medication`: a
# source may POINT AT a Medication instead of carrying its code, so the code is COALESCEd with the View's.
DRUG_MAP_JOIN = (
    "LEFT JOIN omop.omop_conceptmap AS cm\n"
    "       ON u.source_code = cm.concept_code\n"
    "      AND u.source_system = cm.source_system"
)
DRUG_MAP_JOIN_WITH_MEDICATION = (
    "LEFT JOIN omop.medication AS m\n"
    "       ON m.id = list_last(string_split(u.medication_reference, '/'))\n"
    + DRUG_MAP_JOIN.replace(
        "u.source_code = cm.concept_code",
        "COALESCE(u.source_code, m.source_code) = cm.concept_code",
    ).replace(
        "u.source_system = cm.source_system",
        "COALESCE(u.source_system, m.source_system) = cm.source_system",
    )
)


def _drug_type_concept_case() -> str:
    arms = "\n".join(f"        WHEN {_sql_literal(source)} THEN {concept}" for source, concept in DRUG_TYPE_CONCEPTS)
    return f'CASE u."src"\n{arms}\n        ELSE 0\n    END AS "drug_type_concept_id"'


def demo_query_sql(table: str, sql: str) -> str:
    """The DEMO's body for `table`: the manifest Library's SQL, adjusted for the divergent Views.

    Only what the Views gave up is adjusted — a type-concept expression the View no longer carries, and the
    drug side's `medication` lookup. Everything else is the wheel's SQL verbatim; a substitution that does
    not land is a REFUSAL, because a Query naming a column no View produces is a Binder error in the browser.
    """
    if table == "drug_exposure":
        if DRUG_MAP_JOIN not in sql:
            raise SystemExit(
                "build_omop_example: drug_exposure's concept-map join is not the shape this generator "
                f"rewrites for the medication lookup:\n{DRUG_MAP_JOIN}"
            )
        sql = sql.replace(DRUG_MAP_JOIN, DRUG_MAP_JOIN_WITH_MEDICATION)
        rewritten, count = DRUG_TYPE_CONCEPT_EXPRESSION.subn(_drug_type_concept_case(), sql)
        if count == 0:
            # The wheel's own SQL already names each source's type concept (the Views lost theirs), so
            # there is nothing left to move: the divergence this generator exists for is shrinking.
            return sql
        if count != 1:
            raise SystemExit(
                f"build_omop_example: drug_exposure's drug_type_concept_id expression matched {count} times "
                "(expected once); the wheel's SQL moved and this generator must move with it"
            )
        return rewritten
    rewritten, count = TYPE_CONCEPT_EXPRESSION.subn(
        lambda m: f'{EHR_TYPE_CONCEPT} AS "{m.group("column")}"', sql
    )
    if count == 0:
        # condition_occurrence is the one table whose type concept is the map's, not a constant. The check
        # stays: a source view no longer carries a `*_type_concept_id`, so a dangling `x."…_type_concept_id"`
        # read would be a Binder error in the browser, not a smaller example.
        dangling = re.findall(r'[A-Za-z_]\w*\."[a-z_]+_type_concept_id"', sql)
        if dangling:
            raise SystemExit(
                f"build_omop_example: {table} reads a column its Views do not carry ({dangling}); this "
                "generator must rewrite that expression"
            )
        return sql
    if count != 1:
        raise SystemExit(
            f"build_omop_example: {table} has {count} type-concept expressions (expected one)"
        )
    return rewritten


def build_document(pin: dict[str, Any]) -> dict[str, Any]:
    """The one composition: every View (the wheel's, rewritten, plus this example's two), then every Query.

    The concept map is ``athena_concept_map`` — a Query over the ``concept_map`` VIEW, which flattens the
    ConceptMap resource the app inserts (owner, 2026-12-07). Its only dependency is that View, and every
    dependent Query still names the map table.
    """
    manifest = _manifest()
    _refuse_what_has_no_node(manifest)
    tables = _tables(manifest)
    label_by_table, label_by_stem = node_labels(manifest)
    nodes: list[dict[str, Any]] = []
    # 1. The Views, in manifest order — the wheel's 13 (rewritten to carry no vocabulary) and then this
    #    example's own two. The wheel's ConceptMap View is NOT one of them: the map is a resource now.
    for stem, label in label_by_stem.items():
        if not SQL_NAME.match(label):
            raise SystemExit(f"build_omop_example: the table name {label!r} is not a sql-name")
        nodes.append(_view_node(label, demo_view(stem)))
    # 2. Every SQLQuery the manifest names, labelled with its table name, reading its Views by label.
    for table, library_file in manifest["sql_queries"].items():
        if not SQL_NAME.match(table):
            raise SystemExit(f"build_omop_example: the table name {table!r} is not a sql-name")
        _title, sql = _library(library_file)
        # The demo's own adjustments, in the MANIFEST's spelling (they name `omop.<table>` and the wheel's
        # columns), so `_read_tables` sees every table the shipped SQL will read.
        sql = demo_query_sql(table, sql)
        read = _read_tables(sql, tables, table)
        # Owner, 2026-12-04: a table reads only the code systems IT can use — a SYSTEM filter on each
        # concept-map join (never a code filter: any code within those systems still resolves dynamically).
        labelled = QUALIFIED.sub(lambda m: f'"{label_by_table[m.group(1)]}"', sql)
        filtered = apply_concept_map_system_filters(labelled, concept_map_system_sets(sql, table))
        dependency_labels = [label_by_table[name] for name in read]
        nodes.append(_query_node(table, filtered, dependency_labels))
    # 3. The concept map itself, under the label every dependent Query names.
    nodes.append(_query_node(CONCEPTMAP_TABLE, conceptmap_query_sql(pin), [CONCEPT_MAP_VIEW]))

    labels = [node["label"] for node in nodes]
    duplicates = sorted({label for label in labels if labels.count(label) > 1})
    if duplicates:
        raise SystemExit(f"build_omop_example: these labels are not unique: {duplicates}")
    missing = sorted(
        {
            dependency
            for node in nodes
            if node["kind"] == "query"
            for dependency in node["dependsOn"]
            if dependency not in labels
        }
    )
    if missing:
        raise SystemExit(
            f"build_omop_example: a Query depends on labels this example does not hold: {missing}"
        )
    if DEFAULT_NODE not in labels:
        raise SystemExit(
            f"build_omop_example: the default node {DEFAULT_NODE!r} is not a node of this example"
        )
    return {
        "compose": 3,
        "name": "OMOP (all tables)",
        "description": (
            "Every OMOP CDM table the fhir4ds mapping produces, over the FHIR resources in this workspace. "
            "The concept map is the terminology server's translation of the codes this data carries, "
            "inserted when the workspace loads as one ConceptMap resource (id athena-crosswalk) that the "
            "concept_map View reads, so this example needs that server to be reachable."
        ),
        "nodes": nodes,
        "source": concept_source_declaration(pin),
    }


def build_files(pin: dict[str, Any]) -> dict[str, bytes]:
    """Every file of the zip: the composition extras (with the data it declares) and the example's note."""
    document = build_document(pin)
    remote = remote_data_urls()
    files: dict[str, bytes] = {
        # The extras carrier the Cleanroom's package loader reads (lib/madiePackage.ts): the workspace's one
        # canvas, the node it opens on, and the data files it reads. NOT a MADiE concept — a cleanroom extra,
        # like view-*/parameters.json.
        "resources/extras/compose.json": (
            json.dumps(
                {"document": document, "activeNode": DEFAULT_NODE, "remoteData": remote},
                ensure_ascii=False,
                indent=2,
            )
            + "\n"
        ).encode("utf-8"),
    }
    files["omop-example.md"] = _note(document, remote).encode("utf-8")
    return files


def _note(document: dict[str, Any], remote: list[str]) -> str:
    """What the example is, for a person who unzips it (the app never reads this file)."""
    views = [n["label"] for n in document["nodes"] if n["kind"] == "view"]
    queries = [n["label"] for n in document["nodes"] if n["kind"] == "query"]
    source = document["source"]
    return (
        "# OMOP (all tables) — CQL Cleanroom example\n\n"
        f"Every table the fhir4ds OMOP mapping produces: {len(views)} Views and {len(queries)} Queries. "
        f"The Cleanroom opens on `{DEFAULT_NODE}`.\n\n"
        "## The data is fetched, not bundled\n\n"
        "This package carries no FHIR resources: it declares the files below, and the app reads them at load\n"
        "time from the public Hugging Face dataset — the same one the Viewing Room's OMOP samples read.\n\n"
        + "".join(f"- {url}\n" for url in remote)
        + "\n## It needs the terminology demo server\n\n"
        "`athena_concept_map` reads the `concept_map` View, over the one ConceptMap resource the app inserts\n"
        "when this workspace loads (id `athena-crosswalk`): the codes in the data are translated by the\n"
        "terminology server\n"
        f"({source['endpoint']}, {source['operation']}, map {source['concept_map']},\n"
        f"release {source['release']}).\n"
        "No concept map is in this package and none is downloaded: if the server cannot be reached — or the\n"
        "browser's origin is not one the server allows — the translation fails and says so, naming the operation\n"
        "and the endpoint. Nothing falls back to a partial map, so a table that joins the concept map answers\n"
        "nothing rather than answering wrongly.\n\n"
        "The Views carry no vocabulary: `source_code`/`source_system` are each resource's FIRST coding, and\n"
        "every `vocabulary_id` and every `*_type_concept_id` is the Query's own.\n\n"
        "## Views\n\n"
        + "".join(f"- `{label}`\n" for label in views)
        + "\n## Queries\n\n"
        + "".join(f"- `{label}`\n" for label in queries)
    )


def build_zip(files: dict[str, bytes]) -> bytes:
    """The zip, with FIXED metadata so an unchanged example is byte-identical (``--check`` compares bytes)."""
    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name in sorted(files):
            info = zipfile.ZipInfo(name, date_time=ZIP_DATE_TIME)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = ZIP_MODE
            archive.writestr(info, files[name])
    return buffer.getvalue()


def main(argv: list[str]) -> int:
    flags = set(argv[1:])
    if flags - {"--check", "--offline", "--update-pin"} or (
        "--update-pin" in flags and "--check" in flags
    ):
        print(__doc__, file=sys.stderr)
        return 2
    if "--offline" in flags and "--check" not in flags:
        print(
            f"build_omop_example: --offline only means something with --check\n{__doc__}",
            file=sys.stderr,
        )
        return 2
    if not OMOP.is_dir():
        print(f"build_omop_example: the wheel source is not at {OMOP}", file=sys.stderr)
        return 1
    if "--update-pin" in flags:
        pin = update_pin()
    else:
        pin = load_pin()
    content = build_zip(build_files(pin))
    if len(content) > MAX_EXAMPLE_BYTES:
        raise SystemExit(
            f"build_omop_example: the example would be {len(content)} bytes (> {MAX_EXAMPLE_BYTES}); "
            "no data may ride along beyond the example's own FHIR resources"
        )
    current = OUT.read_bytes() if OUT.exists() else None
    if current == content:
        print(f"unchanged  {OUT.relative_to(REPO)}")
    elif "--check" in flags:
        print(
            f"DIFFERS    {OUT.relative_to(REPO)} (run scripts/build_omop_example.py)",
            file=sys.stderr,
        )
        return 1
    else:
        OUT.parent.mkdir(parents=True, exist_ok=True)
        OUT.write_bytes(content)
        print(f"wrote      {OUT.relative_to(REPO)} ({len(content)} bytes)")
    if "--check" in flags and "--offline" not in flags:
        return _check_server(pin)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
