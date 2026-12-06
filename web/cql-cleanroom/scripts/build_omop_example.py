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

The concept map is the terminology demo server's (owner, 2026-12-05): the app translates THIS dataset's
codes against it (`ConceptMap/$translate`) and materialises them as `concept_map_translations`, which the
`athena_concept_map` Query reads. No Parquet file, no URL in any SQL, no dataset ConceptMap.

Labels are TABLE NAMES, because a label is the table name a Query reads:
``person_source``, ``visit_occurrence_source``, …, the manifest's ``sql_queries``
keys (``person``, ``drug_exposure``, …) for the Queries, and ``athena_concept_map``
for the Query that projects the resolved translations (the owner's name for it).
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
from typing import Any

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
# The resolved translations table the app materialises (owner's name) and the node that projects it.
CONCEPT_MAP_TABLE = "concept_map_translations"
CONCEPTMAP_TABLE = "athena_concept_map"
# The column the translations table holds a code's system in.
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
    """Every table the mapping produces: table name -> the view stem it comes from."""
    tables: dict[str, str] = {}
    for stem in manifest["views"]:
        tables[_stem_table_name(stem)] = stem
    for table, stem in manifest.get("materialize", {}).items():
        if stem not in manifest["views"]:
            raise SystemExit(f"build_omop_example: materialize names an unknown view stem {stem!r}")
        tables[table] = stem
    return tables


def _labels(manifest: dict, tables: dict[str, str]) -> tuple[dict[str, str], dict[str, str]]:
    """The label of every table, and of every view stem.

    A label is the TABLE NAME a Query reads: the MATERIALIZE name where the manifest overrides one
    (``drug_exposure__medication_request``, not ``drug_exposure_medication_request_source``), the stem's own
    table name otherwise. So the ConceptMap stem's label is ``omop_conceptmap`` — that is the table the
    dependent SQL reads, and R23 keeps it as a QUERY (the server map plus the dataset supplement).
    """
    label_by_stem: dict[str, str] = {stem: _stem_table_name(stem) for stem in manifest["views"]}
    for table, stem in (manifest.get("materialize") or {}).items():
        label_by_stem[stem] = table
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
# The set is DERIVED, not written down per table:
#   1. the literal the join itself names (`person` joins on `cm.source_system = '<uri>'`), else
#   2. the systems the source View's own expression for that column names — its `%<name>_uri`
#      constants, which are the codings it prefers, plus
#   3. the systems its FALLBACK can emit (`code.coding.system.first()`, which is any system in the
#      data) — enumerated from the data the example ships, below.
#
# WHERE (3) COMES FROM (measured 2026-12-04 on the three declared NDJSON files, 2823 resources):
#   Encounter.class.system             -> http://terminology.hl7.org/CodeSystem/v3-ActCode (1284/1284)
#   MedicationRequest.medication       -> http://www.nlm.nih.gov/research/umls/rxnorm    (1143/1143)
#   Immunization.vaccineCode.system    -> http://hl7.org/fhir/sid/cvx                     (318/318)
#   the dataset's ConceptMaps source   -> administrative-gender, v3-ActCode, condition-category,
#                                         rxnorm, cvx  (the supplement answers these; the server map
#                                         holds none of the first three, so the join needs them)
#   Condition / Procedure / Observation / DeviceUsage: no resource of that type is in the data, so their
#   sets are the View's own named systems only.
#
# The filter is a SUPERSET of what the mapping can resolve today, and it is exact for the shipped data:
# a code in a system that is NOT listed is not searched (its concept id falls back to 0) while the ROW
# COUNT never changes — the joins are LEFT JOINs. Re-measure (3) when the dataset changes.
OBSERVED_SYSTEMS: dict[tuple[str, str], list[str]] = {
    ("visit-occurrence-source-view", "source_system"): [
        "http://terminology.hl7.org/CodeSystem/v3-ActCode",
    ],
    ("condition-occurrence-source-view", "category_source_system"): [
        "http://terminology.hl7.org/CodeSystem/condition-category",
    ],
    ("drug-exposure-medication-request-source-view", "source_system"): [
        "http://www.nlm.nih.gov/research/umls/rxnorm",
    ],
    ("drug-exposure-medication-statement-source-view", "source_system"): [
        "http://www.nlm.nih.gov/research/umls/rxnorm",
    ],
    ("drug-exposure-medication-administration-source-view", "source_system"): [
        "http://www.nlm.nih.gov/research/umls/rxnorm",
    ],
    ("drug-exposure-medication-dispense-source-view", "source_system"): [
        "http://www.nlm.nih.gov/research/umls/rxnorm",
    ],
    ("drug-exposure-immunization-source-view", "source_system"): [
        "http://hl7.org/fhir/sid/cvx",
    ],
}
# The map join, in BOTH spellings: the manifest's own `LEFT JOIN omop.omop_conceptmap AS cm` (what the
# systems are derived from) and the labelled `LEFT JOIN "athena_concept_map" AS cm` the example ships (what
# the filter is written into). One join, before and after the label rewrite.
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
# `<x>.source_system = <alias>.source_system` — the join compares the source column with the map's.
SOURCE_SYSTEM_COLUMN = re.compile(
    r"\b([A-Za-z_][A-Za-z0-9_]*)\.([A-Za-z_][A-Za-z0-9_]*)\s*=\s*([A-Za-z_][A-Za-z0-9_]*)\.source_system"
)


def _cte_body(sql: str, name: str) -> str | None:
    """The body of `WITH <name> AS ( ... )` — up to the line that closes it (the queries are written that way)."""
    start = re.search(r"\b" + re.escape(name) + r"\s+AS\s*\(", sql)
    if not start:
        return None
    end = sql.find("\n)", start.end())
    return sql[start.end() : end if end >= 0 else len(sql)]


def _source_stems(sql: str, local_alias: str, tables: dict[str, str]) -> list[str]:
    """The View stems behind one local alias: `FROM <source> AS <alias>`, where `<source>` is either a
    table of the mapping (`omop.<name>`) or one of the query's own WITH clauses (`drug_exposure` unions
    its five Views through one)."""
    source = re.search(
        r"\bFROM\s+\"?([A-Za-z_][A-Za-z0-9_.]*)\"?\s+AS\s+" + re.escape(local_alias) + r"\b",
        sql,
        re.IGNORECASE,
    )
    if source is None:
        raise SystemExit(
            f"build_omop_example: the concept-map join reads {local_alias!r}, which this query never declares "
            "(no `FROM … AS " + local_alias + "`); this generator cannot derive its code systems"
        )
    name = source.group(1).split(".")[-1]
    if name in tables:
        return [tables[name]]
    body = _cte_body(sql, name)
    if body is None:
        raise SystemExit(
            f"build_omop_example: the concept-map join reads {local_alias!r} from {name!r}, which is neither a table "
            "of the mapping nor one of the query's own WITH clauses; this generator cannot derive its code systems"
        )
    stems = [m.group(1) for m in QUALIFIED.finditer(body)]
    unknown = [called for called in stems if called not in tables]
    if unknown or not stems:
        raise SystemExit(
            f"build_omop_example: the WITH clause {name!r} reads {unknown or 'nothing'}, which the mapping does not "
            "produce; this generator cannot derive its code systems"
        )
    return [tables[called] for called in dict.fromkeys(stems)]


def _named_systems(stem: str, column: str) -> list[str]:
    """The `%<name>` code systems the View's own expression for `column` names, in its order."""
    view = _view_json(stem)
    constants = {
        str(c["name"]): str(c.get("valueString") or "") for c in view.get("constant") or []
    }
    paths: list[str] = []

    def walk(select: list[dict]) -> None:
        for item in select:
            for col in item.get("column") or []:
                if col.get("name") == column:
                    paths.append(str(col.get("path") or ""))
            walk(item.get("select") or [])

    walk(view["select"])
    systems: list[str] = []
    for path in paths:
        for name in re.findall(r"%([A-Za-z][A-Za-z0-9_]*)", path):
            if name in constants and constants[name].startswith(("http://", "https://", "urn:")):
                if constants[name] not in systems:
                    systems.append(constants[name])
    return systems


def concept_map_system_sets(sql: str, tables: dict[str, str], what: str) -> dict[str, list[str]]:
    """For each concept-map join in `sql`, the code systems that join can match — `{alias: [system, …]}`.

    Empty (no map join) for a table that reads no concept. A join whose systems cannot be derived is a
    REFUSAL: a silent whole-map read is exactly what this replaced.
    """
    lines = sql.splitlines()
    sets: dict[str, list[str]] = {}
    for index, line in enumerate(lines):
        head = MAP_JOIN.match(line)
        if not head:
            continue
        alias = head.group(3)
        block: list[str] = []
        for later in lines[index + 1 :]:
            if not ON_LINE.match(later):
                break
            block.append(later)
        joined = "\n".join(block)
        literal = next(
            (m.group(2) for m in MAP_SYSTEM_LITERAL.finditer(joined) if m.group(1) == alias), None
        )
        if literal is not None:
            sets[alias] = [literal]
            continue
        column = next(
            (
                (m.group(1), m.group(2))
                for m in SOURCE_SYSTEM_COLUMN.finditer(joined)
                if m.group(3) == alias
            ),
            None,
        )
        if column is None:
            raise SystemExit(
                f"build_omop_example: {what} joins {CONCEPTMAP_TABLE} as {alias!r} on something that is neither a "
                f"system literal nor a source_system column: {joined.strip()!r}"
            )
        local_alias, field = column
        systems: list[str] = []
        for stem in _source_stems(sql, local_alias, tables):
            for system in [*_named_systems(stem, field), *OBSERVED_SYSTEMS.get((stem, field), [])]:
                if system not in systems:
                    systems.append(system)
        if not systems:
            raise SystemExit(
                f"build_omop_example: {what} joins {CONCEPTMAP_TABLE} as {alias!r} on {local_alias}.{field}, and no "
                "code system could be derived for it (the View names none and the data observation is empty). "
                "Measure the field and add it to OBSERVED_SYSTEMS — never fall back to the whole map silently."
            )
        sets[alias] = systems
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
    for index, line in enumerate(lines):
        head = MAP_JOIN.match(line)
        if not head:
            continue
        alias = head.group(3)
        systems = sets.get(alias)
        if not systems:
            continue
        block = [j for j in range(index + 1, len(lines)) if ON_LINE.match(lines[j])]
        block = block[
            : next((n for n in range(len(block)) if block[n] != index + 1 + n), len(block))
        ]
        if not block:
            raise SystemExit(
                f"build_omop_example: the concept-map join as {alias!r} has no ON clause this generator can read"
            )
        joined = "\n".join(lines[j] for j in block)
        if any(m.group(1) == alias for m in MAP_SYSTEM_LITERAL.finditer(joined)):
            continue
        inserts[max(block)] = _system_filter_lines(systems, alias)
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
            raise SystemExit(
                "build_omop_example: conceptmap-view.json has a non-object select item"
            )
        for column in item.get("column") or []:
            out.append(str(column["name"]))
        _view_columns(item.get("select") or [], out)
    return out


def _view_vocabulary_rule(view: dict[str, Any], column_name: str) -> list[tuple[str, str]]:
    """The View's own vocabulary rule, as (system uri, vocabulary id) pairs in its order.

    ``conceptmap-view.json`` names a system's vocabulary with a nested ``iif(source = '<uri>', '<id>', …)`` chain
    over its ``*_uri`` constants and falls back to the system itself. The generator re-reads that chain (never a
    copy of it), so a change to the View's rule lands here on the next regeneration.
    """
    constants = {str(c["name"]): str(c["valueString"]) for c in view.get("constant") or []}
    paths: list[str] = []

    def walk(select: list[dict]) -> None:
        for item in select:
            for column in item.get("column") or []:
                if column.get("name") == column_name:
                    paths.append(str(column["path"]))
            walk(item.get("select") or [])

    walk(view["select"])
    if len(paths) != 1:
        raise SystemExit(
            f"build_omop_example: conceptmap-view.json must define {column_name!r} exactly once (found {len(paths)})"
        )
    rule: list[tuple[str, str]] = []
    for constant, label in re.findall(
        r"iif\(source\s*=\s*%([A-Za-z][A-Za-z0-9_]*)\s*,\s*'([^']*)'", paths[0]
    ):
        if constant not in constants:
            raise SystemExit(
                f"build_omop_example: {column_name} uses %{constant}, which the View does not declare"
            )
        rule.append((constants[constant], label))
    if not rule:
        raise SystemExit(
            f"build_omop_example: {column_name} is not the expected iif(source = %<uri>, '<id>', …) chain: {paths[0]}"
        )
    return rule


def vocabulary_expression(
    view: dict[str, Any], descriptor_vocabularies: dict[str, str], server_system: str
) -> str:
    """``vocabulary_id`` over the server file: the View's own rule first, then the vocabularies the descriptor
    names for systems the View's rule does not know, else the system (the View's fallback)."""
    rule = _view_vocabulary_rule(view, "vocabulary_id")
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
    """The ``athena_concept_map`` Query body: the dataset's resolved translations, plus the anchors.

    ``concept_map_translations`` is the app's table: one row per ``(source_system, source_code)`` the
    LOADED data carries, with the concept id the terminology server answered (``'0'`` when it has no
    correspondence). This node only projects it into the shape the OMOP Queries join — vocabulary name,
    system, code, concept id — and adds the FHIR-vocabulary anchors, which WIN over the table's zeros
    via the anti-join (a server release that ever maps one of those codes still … does not, and the
    anchor is the vocabulary fact either way).

    The anchors are anti-joined AGAINST the table, so one code never answers twice: the dependent
    Queries are LEFT JOINs, and a duplicate map row would fan every one of them out (measured once at 25
    patients → 50).
    """
    view = _view_json(CONCEPTMAP_STEM)
    columns = _view_columns(view["select"], [])
    projection = ["vocabulary_id", "source_system", "concept_code", "concept_id", "concept_name", "equivalence"]
    if sorted(columns) != sorted(projection):
        raise SystemExit(
            f"build_omop_example: conceptmap-view.json now has the columns {columns}; the OMOP Queries expect "
            f"{projection} and this generator produces exactly those"
        )
    vocabulary = vocabulary_expression(view, pin["vocabularies"], SERVER_SYSTEM)
    # The map's shape: what the resolved table gives, plus the two columns nobody supplies (an AthenA
    # translation carries no display name, and every row it answers is an equivalence).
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
            "-- which no Athena source-code map can express; they win over the table's rows for those codes.\n"
        )
    return (
        "-- athena_concept_map: the OMOP concept ids for the codes in THIS dataset, translated by the\n"
        f"-- terminology server ({CONCEPT_TRANSLATE_OPERATION}) and materialised as {CONCEPT_MAP_TABLE}.\n"
        f"-- Generated by web/cql-cleanroom/scripts/build_omop_example.py (server release {pin['release']}).\n"
        + anchor_note
        + "WITH translated AS (\n"
        "SELECT\n"
        f"    {vocabulary} AS vocabulary_id,\n"
        "    source_system,\n"
        "    source_code,\n"
        "    concept_id\n"
        f'FROM "{CONCEPT_MAP_TABLE}"\n'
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
    """A View node: the ViewDefinition from the wheel source, labelled with its TABLE name.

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
    needs to see WHERE a concept id came from. Plus the table the app materialises and the one code field
    the mapping reads without a system.

    ``vocabularies`` is the descriptor's own map (``vocabulary id -> system uri``) verbatim: it is the
    server's provenance, and the map Query's own CASE adds the View's rule for the systems the descriptor
    does not name (``CPT4``, and the HCPCS OID) on top of it.
    """
    return {
        "endpoint": TERMINOLOGY_ENDPOINT,
        "release": pin["release"],
        "operation": CONCEPT_TRANSLATE_OPERATION,
        "concept_map": ATHENA_CONCEPT_MAP,
        "target_system": ATHENA_TARGET_SYSTEM,
        "table": CONCEPT_MAP_TABLE,
        "vocabularies": {str(k): str(v) for k, v in sorted(pin["vocabularies"].items())},
        "code_paths": [dict(path) for path in SYSTEMLESS_CODE_PATHS],
        "used_by": [CONCEPTMAP_TABLE],
    }


def node_labels(manifest: dict[str, Any]) -> tuple[dict[str, str], dict[str, str]]:
    """The label of every table and of every manifest stem, with the concept map's rename applied.

    The manifest's map table is a NODE named ``athena_concept_map`` (owner, 2026-12-05): every dependent
    Query's SQL names it, so the rewrite and this test must both come from HERE.
    """
    tables = _tables(manifest)
    label_by_table, label_by_stem = _labels(manifest, tables)
    label_by_stem[CONCEPTMAP_STEM] = CONCEPTMAP_TABLE
    label_by_table[MANIFEST_CONCEPTMAP_TABLE] = CONCEPTMAP_TABLE
    return label_by_table, label_by_stem


def build_document(pin: dict[str, Any]) -> dict[str, Any]:
    """The one composition: every View of the mapping, then every Query over them, then the concept map.

    The concept map is ``athena_concept_map`` — a Query over the ``concept_map_translations`` table the app
    resolves for this dataset (owner, 2026-12-05). It has NO dependency: the table is not a node, it is the
    result of translating the data's own codes. There is no dataset ConceptMap View (the ConceptMap arm
    went with the Parquet file) and every dependent Query still names the map table.
    """
    manifest = _manifest()
    _refuse_what_has_no_node(manifest)
    tables = _tables(manifest)
    label_by_table, label_by_stem = node_labels(manifest)
    nodes: list[dict[str, Any]] = []
    # 1. The Views, in manifest order, each labelled with the TABLE the SQL reads. The ConceptMap View is
    #    NOT one of them: its rows are the resolved translations now, not a flattening of ConceptMap
    #    resources, so a View over the dataset could only ever answer 0 rows.
    for stem in manifest["views"]:
        if stem == CONCEPTMAP_STEM:
            continue
        label = label_by_stem[stem]
        if not SQL_NAME.match(label):
            raise SystemExit(f"build_omop_example: the table name {label!r} is not a sql-name")
        nodes.append(_view_node(label, _view_json(stem)))
    # 2. Every SQLQuery the manifest names, labelled with its table name, reading its Views by label.
    for table, library_file in manifest["sql_queries"].items():
        if not SQL_NAME.match(table):
            raise SystemExit(f"build_omop_example: the table name {table!r} is not a sql-name")
        _title, sql = _library(library_file)
        read = _read_tables(sql, tables, table)
        # Owner, 2026-12-04: a table reads only the code systems IT can use — a SYSTEM filter on each
        # concept-map join, derived from the join and the source View's own expression (never a guess and
        # never a code filter: any code within those systems still resolves dynamically).
        labelled = QUALIFIED.sub(lambda m: f'"{label_by_table[m.group(1)]}"', sql)
        # The systems are derived from the MANIFEST's own spelling (`FROM omop.<table> AS x`), then the
        # filter is applied to the labelled SQL the example ships — one join either way.
        filtered = apply_concept_map_system_filters(
            labelled, concept_map_system_sets(sql, tables, table)
        )
        dependency_labels = [label_by_table[name] for name in read]
        nodes.append(_query_node(table, filtered, dependency_labels))
    # 3. The concept map itself, under the label every dependent Query names.
    nodes.append(_query_node(CONCEPTMAP_TABLE, conceptmap_query_sql(pin), []))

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
            "resolved when the workspace loads, so this example needs that server to be reachable."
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
        "`athena_concept_map` reads `concept_map_translations`, which the app builds when this workspace\n"
        "loads: the codes in the data are translated by the terminology server\n"
        f"({source['endpoint']}, {source['operation']}, map {source['concept_map']},\n"
        f"release {source['release']}).\n"
        "No concept map is in this package and none is downloaded: if the server cannot be reached — or the\n"
        "browser's origin is not one the server allows — the translation fails and says so, naming the operation\n"
        "and the endpoint. Nothing falls back to a partial map, so a table that joins the concept map answers\n"
        "nothing rather than answering wrongly.\n\n"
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
