#!/usr/bin/env python3
"""Build the Cleanroom's OMOP example workspace (``public/examples/omop-workspace.zip``).

The owner (2026-12-04): "can we add all of the omop views/queries (and athena
data) into cql cleanroom making one of the omop tables the default?" So this
script writes ONE bundled example that holds the WHOLE OMOP mapping — every
ViewDefinition in the wheel source ``fhir4ds/viewdef/resources/omop`` and every
SQLQuery the manifest names — as the Views and Queries of the workspace's one
canvas, plus the FHIR resources the views read.

What the zip holds (a MADiE-layout package, the shape ``lib/madiePackage.ts``
reads):

    resources/extras/compose.json   {"document": <v3 composition>, "activeNode": "drug_exposure"}
    tests/omop/<n>-<Type>-<id>.json the example's FHIR resources (one file each; ~1 MB total)
    omop-example.md                 what the example is and what it needs (never read by the app)

Why the resources ride as ``tests/<case>/*.json``: the package loader already
turns those into the workspace dataset (``madiePackage.ts`` step 8), which is
the ``resources`` table every View of this example reads. There is NO ConceptMap
resource among them (stripped at generation time): the concept map comes from
the terminology demo server (R23), never from a snapshot in the repo.

Labels are TABLE NAMES, because a label is the table name a Query reads:
``person_source``, ``visit_occurrence_source``, …, ``dataset_conceptmap`` for the
ConceptMap View, the manifest's ``sql_queries`` keys (``person``,
``drug_exposure``, …) for the Queries, and ``omop_conceptmap`` for the Query that
reads the server's map (R23 keeps that label so dependent SQL is unchanged).
``omop.<name>`` in a Library's SQL is rewritten to ``"<name>"``; a reference to a
table this generator produces no node for is a REFUSAL, never a smaller example.

The default node is ``drug_exposure`` — the workspace's ``activeNode``, part of
the example itself, not a special case in the app.

The server release is PINNED in the viewing room's pin file
(``web/viewing-room/scripts/omop_concept_map_pin.json`` — ONE pin for both apps,
so the two apps cannot pin different releases). The browser never calls the
descriptor: it reads the one pinned file. The map file itself is never
committed, shipped in the package or placed under ``public/``.

Usage (from ``web/cql-cleanroom``)::

    python3 scripts/build_omop_example.py                    # write (offline, from the pin)
    python3 scripts/build_omop_example.py --check            # exit 1 on drift OR a new server release
    python3 scripts/build_omop_example.py --check --offline  # exit 1 on drift only (no network)
    python3 scripts/build_omop_example.py --update-pin       # fetch the descriptor, re-pin, write

``--check`` rebuilds the zip in memory and compares BYTES (the zip is written
with fixed timestamps, so an unchanged example is byte-identical), then asks the
server's descriptor for its current release and md5: a release or md5 other than
the pinned one is exit 1 too (release prep re-pins deliberately with
``--update-pin``, it never drifts). A server that cannot be reached is exit 3 —
a check that could not look is not a passed check.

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
# The fixtures: the FHIR resources the viewing room ships for its OMOP samples. The union, deduplicated by
# (resourceType, id) — NOT the 9 MB Hugging Face dataset, and NOT a copy under web/: these are the repo's own.
FIXTURE_SAMPLES = REPO / "web" / "viewing-room" / "public" / "samples"
# R23: ONE pin for both apps (the viewing room writes it, this script reads and can re-pin it).
PIN = REPO / "web" / "viewing-room" / "scripts" / "omop_concept_map_pin.json"
DESCRIPTOR_URL = "https://fhir4ds-terminology-demo-server.hf.space/athena/concept-map"
CONCEPTMAP_TABLE = "omop_conceptmap"
DATASET_CONCEPTMAP_TABLE = "dataset_conceptmap"
# The server file's column that holds the system a code belongs to (the View's ``group.source``).
SERVER_SYSTEM = "source_system_uri"
# The node the example OPENS on (the owner's "making one of the omop tables the default").
DEFAULT_NODE = "drug_exposure"
MD5 = re.compile(r"^[0-9a-f]{32}$")
SQL_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")
# A table the SQL reads, as today's manifest path wrote it: `omop.<name>`, optionally quoted.
QUALIFIED = re.compile(r"\bomop\s*\.\s*\"?([A-Za-z_][A-Za-z0-9_]*)\"?", re.IGNORECASE)
# The resources are FHIR only: the concept map comes from the server (R23), so a ConceptMap resource is stripped.
STRIPPED_RESOURCE_TYPES = ("ConceptMap",)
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
# The fixtures (FHIR resources only — no concept-map snapshot)
# --------------------------------------------------------------------------------------------------


def _fixtures() -> list[dict]:
    """The union of the viewing room's OMOP sample resources, deduplicated by (resourceType, id).

    Sorted by (resourceType, id) so the zip is byte-reproducible whatever order the sample files are in.
    A ConceptMap resource is STRIPPED and counted: R23's map is the server's, and a snapshot in the
    example would silently answer for a release the example does not pin.
    """
    seen: dict[tuple[str, str], dict] = {}
    stripped: set[tuple[str, str]] = set()
    files = sorted(FIXTURE_SAMPLES.glob("omop-*/resources.ndjson"))
    if not files:
        raise SystemExit(f"build_omop_example: no OMOP sample fixtures under {FIXTURE_SAMPLES}")
    for path in files:
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line:
                continue
            resource = json.loads(line)
            kind = resource.get("resourceType")
            ident = resource.get("id")
            if not isinstance(kind, str) or not kind or not isinstance(ident, str) or not ident:
                raise SystemExit(
                    f"build_omop_example: {path} holds a resource without resourceType/id"
                )
            if kind in STRIPPED_RESOURCE_TYPES:
                stripped.add((kind, ident))
                continue
            seen[(kind, ident)] = resource
    if stripped:
        print(
            f"stripped   {len(stripped)} ConceptMap resource(s): the concept map is the server's (R23), never a snapshot here"
        )
    return [seen[key] for key in sorted(seen)]


# --------------------------------------------------------------------------------------------------
# R23: the server concept map (same algorithm as web/viewing-room/scripts/build_omop_compose_samples.py)
# --------------------------------------------------------------------------------------------------


def load_pin() -> dict[str, Any]:
    """The pinned server release, validated. Written by either app's ``--update-pin``."""
    if not PIN.is_file():
        raise SystemExit(
            f"build_omop_example: {PIN} is missing; run this script with --update-pin once"
        )
    pin = json.loads(PIN.read_text(encoding="utf-8"))
    problems = [
        f"{key} must be a non-empty string"
        for key in ("descriptor_url", "file_url", "release")
        if not isinstance(pin.get(key), str) or not pin[key]
    ]
    if not isinstance(pin.get("md5"), str) or not MD5.match(pin["md5"]):
        problems.append("md5 must be 32 lowercase hex digits")
    for key in ("row_count", "size_bytes"):
        if not isinstance(pin.get(key), int) or isinstance(pin[key], bool) or pin[key] <= 0:
            problems.append(f"{key} must be a positive integer")
    vocabularies = pin.get("vocabularies")
    if (
        not isinstance(vocabularies, dict)
        or not vocabularies
        or not all(
            isinstance(k, str) and k and isinstance(v, str) and v for k, v in vocabularies.items()
        )
    ):
        problems.append("vocabularies must be an object of vocabulary id -> system uri")
    if pin.get("descriptor_url") != DESCRIPTOR_URL:
        problems.append(f"descriptor_url must be {DESCRIPTOR_URL}")
    if not pin.get("file_url", "").startswith(f"{DESCRIPTOR_URL}/"):
        problems.append("file_url must be a file under the descriptor's directory")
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
    for key in ("release", "md5", "row_count", "size_bytes"):
        if key not in descriptor:
            raise SystemExit(
                f"build_omop_example: the descriptor at {DESCRIPTOR_URL} lacks {key!r}"
            )
    return descriptor


def _verify_file(pin: dict[str, Any]) -> None:
    """One range request: the file's ETag is its md5 and its length its size (the descriptor's own claims)."""
    request = urllib.request.Request(pin["file_url"], headers={"Range": "bytes=0-0"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            etag = response.headers.get("ETag", "").strip('"')
            total = response.headers.get("Content-Range", "").rsplit("/", 1)[-1]
    except (urllib.error.URLError, OSError) as err:
        raise SystemExit(
            _unreachable(f"the pinned file {pin['file_url']} could not be read ({err})")
        ) from err
    if etag != pin["md5"] or total != str(pin["size_bytes"]):
        raise SystemExit(
            f"build_omop_example: the file {pin['file_url']} does not match its pin (ETag {etag!r} / length "
            f"{total!r}; pinned md5 {pin['md5']} / size {pin['size_bytes']}); it is not immutable as documented"
        )


def update_pin() -> dict[str, Any]:
    """``--update-pin``: fetch the descriptor, verify the file it names, write the SHARED pin."""
    descriptor = fetch_descriptor()
    release = str(descriptor["release"])
    pin = {
        "descriptor_url": DESCRIPTOR_URL,
        "release": release,
        "file_url": f"{DESCRIPTOR_URL}/{release}.parquet",
        "md5": str(descriptor["md5"]),
        "row_count": int(descriptor["row_count"]),
        "size_bytes": int(descriptor["size_bytes"]),
        "vocabularies": {
            str(k): str(v) for k, v in sorted((descriptor.get("vocabularies") or {}).items())
        },
    }
    if not MD5.match(pin["md5"]):
        raise SystemExit(
            f"build_omop_example: the descriptor's md5 {pin['md5']!r} is not 32 hex digits; nothing pinned"
        )
    PIN.write_text(json.dumps(pin, indent=2) + "\n", encoding="utf-8")
    print(
        f"pinned     {PIN.name}: release {pin['release']} md5 {pin['md5']} ({pin['row_count']} rows, {pin['size_bytes']} bytes)"
        "\n           NOTE: the pin is shared with web/viewing-room — run its build_omop_compose_samples.py too,"
        "\n           or its --check will report a new release."
    )
    return pin


def _check_server(pin: dict[str, Any]) -> int:
    """``--check`` against the live descriptor: 0 when it is the pinned release, 1 when it is not."""
    descriptor = fetch_descriptor()
    current = (str(descriptor["release"]), str(descriptor["md5"]))
    if current != (pin["release"], pin["md5"]):
        print(
            f"NEW RELEASE  the terminology demo server now serves release {current[0]} (md5 {current[1]}); the example "
            f"pins {pin['release']} (md5 {pin['md5']}). Decide deliberately: "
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


def conceptmap_query_sql(pin: dict[str, Any]) -> str:
    """The ``omop_conceptmap`` Query body: the pinned server Parquet, plus the dataset rows the server lacks."""
    view = _view_json("conceptmap-view")
    columns = _view_columns(view["select"], [])
    server_columns = {
        "source_system": "source_system_uri",
        "concept_code": "source_code",
        "concept_id": "concept_id",
    }
    if sorted(columns) != sorted([*server_columns, "vocabulary_id", "concept_name", "equivalence"]):
        raise SystemExit(
            f"build_omop_example: conceptmap-view.json now has the columns {columns}; this generator knows how to "
            "produce exactly concept_id, concept_name, equivalence, concept_code, vocabulary_id, source_system from "
            "the server file"
        )
    projection: list[str] = []
    for column in columns:
        if column == "vocabulary_id":
            projection.append(
                f"    {vocabulary_expression(view, pin['vocabularies'], SERVER_SYSTEM)} AS {column}"
            )
        elif column in server_columns:
            source = server_columns[column]
            cast = f"CAST({source} AS VARCHAR)" if column == "concept_id" else source
            projection.append(f"    {cast} AS {column}")
        else:
            # concept_name / equivalence: the server file carries none, so the node says NULL rather than invent one.
            projection.append(f"    NULL::VARCHAR AS {column}")
    listed = ",\n".join(f"    {column}" for column in columns)
    return (
        "-- omop_conceptmap: the OMOP concept map from the terminology demo server\n"
        f"-- (Athena release {pin['release']}, {pin['row_count']} rows, md5 {pin['md5']}),\n"
        "-- plus the rows of the dataset's own ConceptMap for the (system, code) pairs\n"
        "-- the server map does not hold. Generated by web/cql-cleanroom/scripts/build_omop_example.py.\n"
        "WITH server_map AS (\n"
        "SELECT\n"
        + ",\n".join(projection)
        + "\n"
        + f"FROM read_parquet({_sql_literal(pin['file_url'])})\n"
        ")\n"
        f"SELECT\n{listed}\nFROM server_map\n"
        "UNION ALL\n"
        f'SELECT\n{listed}\nFROM "{DATASET_CONCEPTMAP_TABLE}" AS d\n'
        "ANTI JOIN server_map ON server_map.source_system = d.source_system AND server_map.concept_code = d.concept_code\n"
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


def build_document(pin: dict[str, Any]) -> dict[str, Any]:
    """The one composition: every View of the mapping, then every Query (including the server concept map)."""
    manifest = _manifest()
    _refuse_what_has_no_node(manifest)
    tables = _tables(manifest)
    label_by_table, label_by_stem = _labels(manifest, tables)
    nodes: list[dict[str, Any]] = []
    # 1. The Views, in manifest order, each labelled with the TABLE the SQL reads. The ConceptMap View is the
    #    one exception (R23): its label is `dataset_conceptmap`, because `omop_conceptmap` is the Query that
    #    reads the server's map and every dependent SQL already names that.
    for stem in manifest["views"]:
        label = DATASET_CONCEPTMAP_TABLE if stem == "conceptmap-view" else label_by_stem[stem]
        if not SQL_NAME.match(label):
            raise SystemExit(f"build_omop_example: the table name {label!r} is not a sql-name")
        nodes.append(_view_node(label, _view_json(stem)))
    # 2. Every SQLQuery the manifest names, labelled with its table name, reading its Views by label.
    for table, library_file in manifest["sql_queries"].items():
        if not SQL_NAME.match(table):
            raise SystemExit(f"build_omop_example: the table name {table!r} is not a sql-name")
        _title, sql = _library(library_file)
        read = _read_tables(sql, tables, table)
        nodes.append(
            _query_node(
                table,
                QUALIFIED.sub(lambda m: f'"{label_by_table[m.group(1)]}"', sql),
                [label_by_table[name] for name in read],
            )
        )
    # 3. The server concept map as the Query R23 designed, under the label the dependent SQL already reads.
    nodes.append(
        _query_node(CONCEPTMAP_TABLE, conceptmap_query_sql(pin), [DATASET_CONCEPTMAP_TABLE])
    )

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
            "The concept map is read from the terminology demo server at the release pinned below, so this "
            "example needs that server to be reachable."
        ),
        "nodes": nodes,
        "sources": [
            {
                "url": pin["file_url"],
                "release": pin["release"],
                "md5": pin["md5"],
                "row_count": pin["row_count"],
                "size_bytes": pin["size_bytes"],
                "used_by": [CONCEPTMAP_TABLE],
            }
        ],
    }


def build_files(pin: dict[str, Any]) -> dict[str, bytes]:
    """Every file of the zip: the composition extras, the FHIR resources, and the example's own note."""
    document = build_document(pin)
    files: dict[str, bytes] = {
        # The extras carrier the Cleanroom's package loader reads (lib/madiePackage.ts): the workspace's one
        # canvas plus the node it opens on. NOT a MADiE concept — a cleanroom extra, like view-*/parameters.json.
        "resources/extras/compose.json": (
            json.dumps(
                {"document": document, "activeNode": DEFAULT_NODE}, ensure_ascii=False, indent=2
            )
            + "\n"
        ).encode("utf-8"),
    }
    resources = _fixtures()
    width = max(3, len(str(len(resources))))
    for index, resource in enumerate(resources, start=1):
        kind = str(resource["resourceType"])
        ident = str(resource["id"])
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", ident)
        name = f"tests/omop/{str(index).zfill(width)}-{kind}-{safe}.json"
        files[name] = (
            json.dumps(resource, ensure_ascii=False, separators=(",", ":")) + "\n"
        ).encode("utf-8")
    files["omop-example.md"] = _note(document, len(resources)).encode("utf-8")
    return files


def _note(document: dict[str, Any], resource_count: int) -> str:
    """What the example is, for a person who unzips it (the app never reads this file)."""
    views = [n["label"] for n in document["nodes"] if n["kind"] == "view"]
    queries = [n["label"] for n in document["nodes"] if n["kind"] == "query"]
    source = document["sources"][0]
    return (
        "# OMOP (all tables) — CQL Cleanroom example\n\n"
        f"Every table the fhir4ds OMOP mapping produces: {len(views)} Views and {len(queries)} Queries, "
        f"over {resource_count} FHIR resources. The Cleanroom opens on `{DEFAULT_NODE}`.\n\n"
        "## It needs the terminology demo server\n\n"
        "`omop_conceptmap` reads the Athena concept map from\n"
        f"{DESCRIPTOR_URL}\n"
        f"(release {source['release']}, {source['row_count']} rows, md5 {source['md5']}).\n"
        "The map is not in this package and is never shipped: if the server cannot be reached — or the browser's\n"
        "origin is not one the server allows — that Query fails and says so, naming the URL. Nothing falls back to\n"
        "a partial map, so a table that joins the concept map answers nothing rather than answering wrongly.\n\n"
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
        _verify_file(pin)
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
