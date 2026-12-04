#!/usr/bin/env python3
"""Regenerate the three OMOP composition samples (``public/samples/<slug>/compose.json``).

Ruling R12 (feature plan §6.10 f, Amendment 5): the OMOP Query samples are
REAL compositions on the canvas — the OMOP views as ordinary View nodes (their
ViewDefinition JSON copied from the wheel source, including the View over the
loaded ConceptMap resources) and the sample's own SQL as the final Query node,
referring to the views by LABEL (``"person_source"``), never ``omop.<name>``.
No package change: this script reads the wheel SOURCE in the checkout
(``fhir4ds/viewdef/resources/omop``) and writes three small JSON files.

The manifest path (unions, projections) is NOT bridged. Today's manifest has
none (measured: 14 views, 6 materialize overrides, 9 SQLQueries, no
``unions``/``projections``, and no view JSON declares ``Join.view``), so each
sample is N View nodes + ONE Query node. If the manifest ever gains a union, a
projection or a join, this script RAISES naming it — the sample would then
need Query nodes the plan has not designed, and silently dropping them would
be a wrong sample, not a smaller one.

Ruling R23 (USER_DIRECTIVES.md, 2026-12-03): the concept map the OMOP views
join comes from the TERMINOLOGY DEMO SERVER, not from the dataset alone. In
every sample the former View node ``omop_conceptmap`` becomes TWO nodes:

* ``dataset_conceptmap`` — a View node: today's ViewDefinition over the
  ConceptMap resources inside the sample dataset, unchanged;
* ``omop_conceptmap`` — a QUERY node with the SAME label, so every dependent
  Query's SQL is untouched: the server Parquet (``read_parquet('<file url>')``)
  with its columns aliased and cast to EXACTLY the column names, order and
  types the View produced, ``UNION ALL`` a supplement — the
  ``dataset_conceptmap`` rows whose (system, code) pair the server map does not
  hold, by ANTI-JOIN (never a hardcoded list). The CTE is referenced WITHOUT an
  alias in the anti-join on purpose: DuckDB 1.5.6 (desktop, measured
  2026-12-03) fails to bind ``server_map AS s`` inside a correlated subquery
  of a ``UNION`` branch whose CTE reads Parquet ("Referenced table s not
  found"); the ``ANTI JOIN`` form binds on sight and reads as the ruling says.

The server release is PINNED in ``scripts/omop_concept_map_pin.json`` (release,
md5, row_count, size_bytes, file URL). The browser never calls the descriptor:
it reads the one pinned file. The map file itself is never committed, shipped
in the package or placed under ``public/``.

Usage (from ``web/viewing-room``)::

    python3 scripts/build_omop_compose_samples.py                    # write (offline, from the pin)
    python3 scripts/build_omop_compose_samples.py --check            # exit 1 on drift OR a new server release
    python3 scripts/build_omop_compose_samples.py --check --offline  # exit 1 on drift only (no network)
    python3 scripts/build_omop_compose_samples.py --update-pin       # fetch the descriptor, re-pin, write

``--check`` regenerates from the pin and compares bytes (exit 1), then asks
the server's descriptor for its current release and md5: a release or md5 other
than the pinned one is exit 1 too (release prep re-pins deliberately with
``--update-pin``, it never drifts). A server that cannot be reached is exit 3
(a check that could not look is not a passed check).

No third-party import; nothing is imported from ``fhir4ds`` (the two name
rules of ``fhir4ds.viewdef.runner`` are re-implemented below in a few lines,
so regenerating a sample never depends on the package being importable).
"""

from __future__ import annotations

import base64
import json
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
# <repo>/web/viewing-room/scripts -> <repo>/fhir4ds/viewdef/resources/omop (the wheel source).
OMOP = HERE.parents[2] / "fhir4ds" / "viewdef" / "resources" / "omop"
SAMPLES = HERE.parents[0] / "public" / "samples"

# (sample slug, the manifest SQLQuery table the sample's Library is, the wheel-source Library file)
TARGETS = (
    ("omop-person-sqlquery", "person", "person-omop.json"),
    ("omop-encounters", "visit_occurrence", "visit-occurrence-omop.json"),
    ("omop-drug-exposure-sqlquery", "drug_exposure", "drug-exposure-omop.json"),
)

PIN = HERE / "omop_concept_map_pin.json"
# R23: the terminology demo server. The descriptor is read HERE, at generation time, never by the browser.
DESCRIPTOR_URL = "https://fhir4ds-terminology-demo-server.hf.space/athena/concept-map"
CONCEPTMAP_TABLE = "omop_conceptmap"
# The server file's column that holds the system a code belongs to (the View's ``group.source``).
SERVER_SYSTEM = "source_system_uri"
DATASET_CONCEPTMAP_TABLE = "dataset_conceptmap"
MD5 = re.compile(r"^[0-9a-f]{32}$")
SQL_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_]*$")
# A table the SQL reads, as today's manifest path wrote it: `omop.<name>`, optionally quoted (the worker's own shape, `\bomop\.`).
QUALIFIED = re.compile(r"\bomop\s*\.\s*\"?([A-Za-z_][A-Za-z0-9_]*)\"?", re.IGNORECASE)
MAX_SAMPLE_BYTES = 64 * 1024


def _stem_table_name(stem: str) -> str:
    """``fhir4ds.viewdef.runner._stem_table_name``: ``person-source-view`` -> ``person_source``."""
    return stem.replace("-view", "").replace("-", "_").replace(".", "_")


def _union_child_name(table: str, stem: str) -> str:
    """``fhir4ds.viewdef.runner._union_child_name`` (kept for parity; no union exists today)."""
    suffix = stem.replace("-view", "").replace("-", "_")
    family = table.replace("_", "-") + "-"
    if stem.startswith(family):
        suffix = stem[len(family):].replace("-view", "").replace("-", "_")
    return f"{table}__{suffix}"


def _refuse_what_has_no_node(manifest: dict) -> None:
    """Refuse a manifest this generator has no node design for (plan §6.10 f, step 6)."""
    unions = manifest.get("unions") or {}
    projections = manifest.get("projections") or {}
    if unions:
        raise SystemExit(
            "build_omop_compose_samples: the OMOP manifest declares unions "
            f"({', '.join(sorted(unions))}); a union has no composition node yet (plan §6.10 f). "
            "Extend this generator before regenerating the samples."
        )
    if projections:
        raise SystemExit(
            "build_omop_compose_samples: the OMOP manifest declares projections "
            f"({', '.join(sorted(projections))}); a projection has no composition node yet (plan §6.10 f). "
            "Extend this generator before regenerating the samples."
        )
    joins = sorted(stem for stem in manifest["views"] if _view_json(stem).get("joins"))
    if joins:
        raise SystemExit(
            "build_omop_compose_samples: these OMOP views declare a join "
            f"({', '.join(joins)}); a Join.view has no composition node yet (plan §6.10 f). "
            "Extend this generator before regenerating the samples."
        )


def _view_json(stem: str) -> dict:
    return json.loads((OMOP / f"{stem}.json").read_text(encoding="utf-8"))


def _library_sql(name: str) -> tuple[str, str, str]:
    """The Library ``sqlqueries/<name>``: (id, title, the SQL its best content carries — decoded)."""
    library = json.loads((OMOP / "sqlqueries" / name).read_text(encoding="utf-8"))
    sql_entries = [c for c in library["content"] if c.get("contentType", "").startswith("application/sql")]
    if not sql_entries:
        raise SystemExit(f"build_omop_compose_samples: {name} carries no application/sql content")
    # The planner prefers the duckdb dialect; with one SQL content the choice is the only one.
    duckdb = [c for c in sql_entries if "dialect=duckdb" in c.get("contentType", "")]
    content = (duckdb or sql_entries)[0]
    sql = base64.b64decode(content["data"]).decode("utf-8")
    return str(library["id"]), str(library.get("title") or library["id"]), sql


def _tables() -> dict[str, str]:
    """Every table today's plan produces: table name -> the view stem it comes from."""
    manifest = json.loads((OMOP / "manifest.json").read_text(encoding="utf-8"))
    _refuse_what_has_no_node(manifest)
    tables: dict[str, str] = {}
    for stem in manifest["views"]:
        tables[_stem_table_name(stem)] = stem
    for table, stem in manifest.get("materialize", {}).items():
        if stem not in manifest["views"]:
            raise SystemExit(f"build_omop_compose_samples: materialize names an unknown view stem {stem!r}")
        tables[table] = stem
    return tables


def _read_tables(sql: str, tables: dict[str, str], sample: str) -> list[str]:
    """The tables the SQL reads, in order of first use; every one must be a table the plan produces."""
    read: list[str] = []
    for match in QUALIFIED.finditer(sql):
        name = match.group(1)
        if name not in tables:
            raise SystemExit(
                f"build_omop_compose_samples: {sample} reads omop.{name}, which the plan does not produce "
                f"(produced: {', '.join(sorted(tables))}); a union or a projection would land here (plan §6.10 f, step 6)."
            )
        if name not in read:
            read.append(name)
    if not read:
        raise SystemExit(f"build_omop_compose_samples: {sample} reads no omop.<table>; nothing to compose")
    return read


# --------------------------------------------------------------------------------------------------
# R23: the server concept map.
# --------------------------------------------------------------------------------------------------


def load_pin() -> dict[str, Any]:
    """The pinned server release (``omop_concept_map_pin.json``), validated."""
    if not PIN.is_file():
        raise SystemExit(
            f"build_omop_compose_samples: {PIN.name} is missing; run scripts/build_omop_compose_samples.py --update-pin once"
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
    if not isinstance(vocabularies, dict) or not vocabularies or not all(
        isinstance(k, str) and k and isinstance(v, str) and v for k, v in vocabularies.items()
    ):
        problems.append("vocabularies must be an object of vocabulary id -> system uri")
    if pin.get("descriptor_url") != DESCRIPTOR_URL:
        problems.append(f"descriptor_url must be {DESCRIPTOR_URL}")
    if not pin.get("file_url", "").startswith(f"{DESCRIPTOR_URL}/"):
        problems.append("file_url must be a file under the descriptor's directory")
    if problems:
        raise SystemExit("build_omop_compose_samples: " + PIN.name + " is not valid: " + "; ".join(problems))
    return pin


def _unreachable(message: str) -> int:
    """Exit 3 — the server could not be asked. The message goes to stderr first (``SystemExit(3, msg)``
    prints a tuple on Python 3.10 and answers 1, which hid the reason and the code alike)."""
    print(f"build_omop_compose_samples: {message}", file=sys.stderr)
    return 3


def fetch_descriptor() -> dict[str, Any]:
    """The server's CURRENT descriptor (network). ``SystemExit(3)`` when the server cannot be reached."""
    try:
        with urllib.request.urlopen(urllib.request.Request(DESCRIPTOR_URL, headers={"Accept": "application/json"}), timeout=30) as response:
            descriptor = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError) as err:
        raise SystemExit(
            _unreachable(
                f"the terminology demo server could not be reached at {DESCRIPTOR_URL} ({err}); "
                "the pinned release cannot be checked against the server. Re-run --check with --offline to compare the samples "
                "with the pin alone, or --update-pin when the server is back."
            )
        ) from err
    for key in ("release", "md5", "row_count", "size_bytes"):
        if key not in descriptor:
            raise SystemExit(f"build_omop_compose_samples: the descriptor at {DESCRIPTOR_URL} lacks {key!r}")
    return descriptor


def _verify_file(pin: dict[str, Any]) -> None:
    """One range request: the file's ETag is its md5 and its length its size (the descriptor's own claims)."""
    request = urllib.request.Request(pin["file_url"], headers={"Range": "bytes=0-0"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            etag = response.headers.get("ETag", "").strip('"')
            total = response.headers.get("Content-Range", "").rsplit("/", 1)[-1]
    except (urllib.error.URLError, OSError) as err:
        raise SystemExit(_unreachable(f"the pinned file {pin['file_url']} could not be read ({err})")) from err
    if etag != pin["md5"] or total != str(pin["size_bytes"]):
        raise SystemExit(
            f"build_omop_compose_samples: the file {pin['file_url']} does not match its pin "
            f"(ETag {etag!r} / length {total!r}; pinned md5 {pin['md5']} / size {pin['size_bytes']}); it is not immutable as documented"
        )


def update_pin() -> dict[str, Any]:
    """``--update-pin``: fetch the descriptor, verify the file it names, write the pin."""
    descriptor = fetch_descriptor()
    release = str(descriptor["release"])
    pin = {
        "descriptor_url": DESCRIPTOR_URL,
        "release": release,
        "file_url": f"{DESCRIPTOR_URL}/{release}.parquet",
        "md5": str(descriptor["md5"]),
        "row_count": int(descriptor["row_count"]),
        "size_bytes": int(descriptor["size_bytes"]),
        "vocabularies": {str(k): str(v) for k, v in sorted((descriptor.get("vocabularies") or {}).items())},
    }
    if not MD5.match(pin["md5"]):
        raise SystemExit(f"build_omop_compose_samples: the descriptor's md5 {pin['md5']!r} is not 32 hex digits; nothing pinned")
    PIN.write_text(json.dumps(pin, indent=2) + "\n", encoding="utf-8")
    print(f"pinned     {PIN.name}: release {pin['release']} md5 {pin['md5']} ({pin['row_count']} rows, {pin['size_bytes']} bytes)")
    return pin


def _check_server(pin: dict[str, Any]) -> int:
    """``--check`` against the live descriptor: 0 when it is the pinned release, 1 when it is not."""
    descriptor = fetch_descriptor()
    current = (str(descriptor["release"]), str(descriptor["md5"]))
    if current != (pin["release"], pin["md5"]):
        print(
            f"NEW RELEASE  the terminology demo server now serves release {current[0]} (md5 {current[1]}); "
            f"the samples pin {pin['release']} (md5 {pin['md5']}). "
            "Decide deliberately: scripts/build_omop_compose_samples.py --update-pin, then regenerate and re-run the tests.",
            file=sys.stderr,
        )
        return 1
    return 0


def _sql_literal(text: str) -> str:
    if "'" in text:
        raise SystemExit(f"build_omop_compose_samples: {text!r} contains a quote; it cannot be a SQL string literal here")
    return f"'{text}'"


def _view_columns(select: list[dict], out: list[str]) -> list[str]:
    """A ViewDefinition's column names in RESULT order: a select's own columns first, then its nested selects
    (the order the SQL-on-FHIR generator emits, and so the order the former View answered with)."""
    for item in select:
        if not isinstance(item, dict):
            raise SystemExit("build_omop_compose_samples: conceptmap-view.json has a non-object select item")
        for column in item.get("column") or []:
            out.append(str(column["name"]))
        _view_columns(item.get("select") or [], out)
    return out


def _view_vocabulary_rule(view: dict[str, Any], column_name: str) -> list[tuple[str, str]]:
    """The View's own vocabulary rule, as (system uri, vocabulary id) pairs in its order.

    ``conceptmap-view.json`` names a system's vocabulary with a nested ``iif(source = '<uri>', '<id>', …)``
    chain over its ``*_uri`` constants and falls back to the system itself. The generator re-reads that
    chain (never a copy of it), so a change to the View's rule lands here on the next regeneration.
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
        raise SystemExit(f"build_omop_compose_samples: conceptmap-view.json must define {column_name!r} exactly once (found {len(paths)})")
    rule: list[tuple[str, str]] = []
    for constant, label in re.findall(r"iif\(source\s*=\s*%([A-Za-z][A-Za-z0-9_]*)\s*,\s*'([^']*)'", paths[0]):
        if constant not in constants:
            raise SystemExit(f"build_omop_compose_samples: {column_name} uses %{constant}, which the View does not declare")
        rule.append((constants[constant], label))
    if not rule:
        raise SystemExit(f"build_omop_compose_samples: {column_name} is not the expected iif(source = %<uri>, '<id>', …) chain: {paths[0]}")
    return rule


def vocabulary_expression(view: dict[str, Any], descriptor_vocabularies: dict[str, str], server_system: str) -> str:
    """``vocabulary_id`` over the server file: the View's own rule first, then the vocabularies the
    server names for systems the View's rule does not know, else the system (the View's fallback)."""
    rule = _view_vocabulary_rule(view, "vocabulary_id")
    rule.extend((uri, label) for label, uri in sorted(descriptor_vocabularies.items()) if uri not in {known for known, _ in rule})
    whens = "\n".join(f"    WHEN {server_system} = {_sql_literal(uri)} THEN {_sql_literal(label)}" for uri, label in rule)
    return f"CASE\n{whens}\n    ELSE {server_system}\nEND"


def conceptmap_nodes(pin: dict[str, Any]) -> list[dict]:
    """The two nodes that replace the former ``omop_conceptmap`` View: the dataset View, then the server-map Query."""
    view = _view_json("conceptmap-view")
    columns = _view_columns(view["select"], [])
    # The server file's columns (the descriptor's `columns`, pinned by the pytest that reads it).
    server_columns = {"source_system": "source_system_uri", "concept_code": "source_code", "concept_id": "concept_id"}
    if sorted(columns) != sorted([*server_columns, "vocabulary_id", "concept_name", "equivalence"]):
        raise SystemExit(
            f"build_omop_compose_samples: conceptmap-view.json now has the columns {columns}; this generator knows how to "
            "produce exactly concept_id, concept_name, equivalence, concept_code, vocabulary_id, source_system from the server file"
        )
    projection = []
    for column in columns:
        if column == "vocabulary_id":
            projection.append(f"    {vocabulary_expression(view, pin['vocabularies'], SERVER_SYSTEM)} AS {column}")
        elif column in server_columns:
            source = server_columns[column]
            cast = "CAST({} AS VARCHAR)".format(source) if column == "concept_id" else source
            projection.append(f"    {cast} AS {column}")
        else:
            # concept_name / equivalence: the server file carries none, so the node says NULL rather than invent one.
            projection.append(f"    NULL::VARCHAR AS {column}")
    listed = ",\n".join(f"    {column}" for column in columns)
    sql = (
        "-- omop_conceptmap: the OMOP concept map from the terminology demo server\n"
        f"-- (Athena release {pin['release']}, {pin['row_count']} rows, md5 {pin['md5']}),\n"
        "-- plus the rows of the dataset's own ConceptMap for the (system, code) pairs\n"
        "-- the server map does not hold. Generated by scripts/build_omop_compose_samples.py.\n"
        "WITH server_map AS (\n"
        "SELECT\n"
        + ",\n".join(projection)
        + "\n"
        + f"FROM read_parquet({_sql_literal(pin['file_url'])})\n"
        ")\n"
        # DISTINCT (2026-12-04, the Cleanroom's OMOP example found it): the map is a LOOKUP, and a lookup must
        # not answer twice for one code. A dataset holding more than one ConceptMap — the Cleanroom example's
        # three data files each carry one, and two of them map the same codes — otherwise fans out every
        # dependent join (measured there: 25 patients became 50 `person` rows). Two maps that map one code to
        # DIFFERENT concepts still show both rows: that is a data question, not a duplicate.
        "SELECT DISTINCT *\nFROM (\n"
        f"    SELECT\n{listed}\n    FROM server_map\n"
        "    UNION ALL\n"
        f"    SELECT\n{listed}\n    FROM \"{DATASET_CONCEPTMAP_TABLE}\" AS d\n"
        "    ANTI JOIN server_map ON server_map.source_system = d.source_system AND server_map.concept_code = d.concept_code\n"
        ") AS m\n"
    )
    nodes = [
        {
            "kind": "view",
            "label": DATASET_CONCEPTMAP_TABLE,
            "resource": f"https://example.org/ViewDefinition/{DATASET_CONCEPTMAP_TABLE}",
            "viewDefinition": {**view, "name": DATASET_CONCEPTMAP_TABLE},
        },
        {
            "kind": "query",
            "label": CONCEPTMAP_TABLE,
            "resource": f"https://example.org/SQLQuery/{CONCEPTMAP_TABLE}",
            "sql": sql,
            "dependsOn": [DATASET_CONCEPTMAP_TABLE],
        },
    ]
    return nodes


def build_sample(slug: str, library_file: str, pin: dict[str, Any]) -> tuple[dict, bytes]:
    """The composition document for one sample: its View nodes, then its Query node (v3, ``compose: 3``)."""
    tables = _tables()
    pin = load_pin()
    library_id, title, sql = _library_sql(library_file)
    read = _read_tables(sql, tables, slug)
    nodes: list[dict] = []
    for table in read:
        if not SQL_NAME.match(table):
            raise SystemExit(
                f"build_omop_compose_samples: the table name {table!r} is not a sql-name; the generator never rewrites it "
                "(the SQL rewrite must match the label exactly)."
            )
        if table == CONCEPTMAP_TABLE:
            # R23: the server map (a Query under the SAME label) plus the dataset View it supplements from.
            nodes.extend(conceptmap_nodes(pin))
            continue
        nodes.append(
            {
                "kind": "view",
                "label": table,
                "resource": f"https://example.org/ViewDefinition/{table}",
                "viewDefinition": _view_json(tables[table]),
            }
        )
    label = library_id.replace("-", "_")
    if not SQL_NAME.match(label) or label in read:
        raise SystemExit(f"build_omop_compose_samples: the Query label {label!r} is not a sql-name, or collides with a view")
    rewritten = QUALIFIED.sub(lambda m: f'"{m.group(1)}"', sql)
    nodes.append(
        {
            "kind": "query",
            "label": label,
            "resource": f"https://example.org/SQLQuery/{label}",
            "sql": rewritten,
            "dependsOn": list(read),
        }
    )
    library = json.loads((OMOP / "sqlqueries" / library_file).read_text(encoding="utf-8"))
    document = {
        "compose": 3,
        "name": title,
        "description": library.get("description") or title,
        "nodes": nodes,
        # R23: what the composition reads beyond the dataset. Provenance the browser shows and never fetches.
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
    return document, (json.dumps(document, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def build_all(pin: dict[str, Any]) -> dict[Path, bytes]:
    return {SAMPLES / slug / "compose.json": build_sample(slug, library_file, pin)[1] for slug, _table, library_file in TARGETS}


def main(argv: list[str]) -> int:
    flags = set(argv[1:])
    unknown = flags - {"--check", "--offline", "--update-pin"}
    if unknown or "--update-pin" in flags and "--check" in flags:
        print(__doc__, file=sys.stderr)
        return 2
    if not OMOP.is_dir():
        print(f"build_omop_compose_samples: the wheel source is not at {OMOP}", file=sys.stderr)
        return 1
    if "--update-pin" in flags:
        pin = update_pin()
        _verify_file(pin)
    else:
        pin = load_pin()
    check = "--check" in flags
    drift = 0
    for path, content in build_all(pin).items():
        if len(content) > MAX_SAMPLE_BYTES:
            raise SystemExit(f"build_omop_compose_samples: {path.name} would be {len(content)} bytes (> {MAX_SAMPLE_BYTES}); no data may ride along in a sample")
        current = path.read_bytes() if path.exists() else None
        if current == content:
            print(f"unchanged  {path.relative_to(SAMPLES)}")
            continue
        if check:
            print(f"DIFFERS    {path.relative_to(SAMPLES)} (run scripts/build_omop_compose_samples.py)", file=sys.stderr)
            drift += 1
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        print(f"wrote      {path.relative_to(SAMPLES)}")
    if drift:
        return 1
    if check and "--offline" not in flags:
        return _check_server(pin)
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
