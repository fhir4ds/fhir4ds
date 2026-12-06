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

The concept map (owner, 2026-12-05): the former ``omop_conceptmap`` View node is
one QUERY node named ``athena_concept_map``, whose SQL reads
``concept_map_translations`` — the table the app materialises by translating the
codes THIS data carries against the terminology server (``ConceptMap/$translate``).
There is no Parquet file, no ``read_parquet``, no URL and no dataset ConceptMap
supplement: the map is derived from the loaded resources, so a sample needs no
ConceptMap of its own.

The concept-map Query BODY is not written here: it is
``web/cql-cleanroom/scripts/build_omop_example.py``'s ``conceptmap_query_sql``,
imported (one implementation; ``fhir4ds/sqlquery/tests/
test_omop_cleanroom_example.py`` pins that both apps write the same body). The
pin (``scripts/omop_concept_map_pin.json``) is shared with that script and carries
the server release; the document's ``source`` declaration names the endpoint, the
operation and the vocabulary map. No map data is committed, shipped in the
package or placed under ``public/``.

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
# One implementation of the map's SQL and of the pin's shape: the Cleanroom's generator for the SAME
# example family. Imported by path, never copied — `test_omop_cleanroom_example.py` pins the bodies equal.
CLEANROOM_SCRIPTS = HERE.parents[1] / "cql-cleanroom" / "scripts"
if str(CLEANROOM_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(CLEANROOM_SCRIPTS))
import build_omop_example as omop  # noqa: E402

DESCRIPTOR_URL = omop.DESCRIPTOR_URL
CONCEPTMAP_TABLE = omop.CONCEPTMAP_TABLE
# The manifest's own name for the map table (what its SQL reads); every sample rewrites it to the node.
MFST_CONCEPTMAP_TABLE = omop.MANIFEST_CONCEPTMAP_TABLE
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
# The concept map: pinned release, declaration and SQL — ALL of it from the Cleanroom's generator
# --------------------------------------------------------------------------------------------------


def load_pin() -> dict[str, Any]:
    """The pinned server release (``omop_concept_map_pin.json``), validated by the ONE implementation."""
    return omop.load_pin()


def _unreachable(message: str) -> int:
    """Exit 3 — the server could not be asked. The message goes to stderr first."""
    print(f"build_omop_compose_samples: {message}", file=sys.stderr)
    return 3


def fetch_descriptor() -> dict[str, Any]:
    return omop.fetch_descriptor()


def update_pin() -> dict[str, Any]:
    pin = omop.update_pin()
    print(f"           (shared pin: {PIN.relative_to(HERE.parents[1])})")
    return pin


def _check_server(pin: dict[str, Any]) -> int:
    return omop._check_server(pin)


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
    """The ONE node that replaces the former ``omop_conceptmap`` View: a Query over the resolved table.

    The SQL is the Cleanroom example's own (``omop.conceptmap_query_sql``) — same columns, same order,
    same anchors — so the two apps cannot show different concept ids for the same code.
    """
    return [
        {
            "kind": "query",
            "label": CONCEPTMAP_TABLE,
            "resource": f"https://example.org/SQLQuery/{CONCEPTMAP_TABLE}",
            "sql": omop.conceptmap_query_sql(pin),
            "dependsOn": [],
        }
    ]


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
        if table == MFST_CONCEPTMAP_TABLE:
            # The concept map is a Query over the resolved translations, under the label every dependent
            # Query names (`athena_concept_map` is what the rewrite below produces).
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
    rewritten = QUALIFIED.sub(
        lambda m: f'"{CONCEPTMAP_TABLE if m.group(1) == MFST_CONCEPTMAP_TABLE else m.group(1)}"', sql
    )
    nodes.append(
        {
            "kind": "query",
            "label": label,
            "resource": f"https://example.org/SQLQuery/{label}",
            "sql": rewritten,
            "dependsOn": [CONCEPTMAP_TABLE if name == MFST_CONCEPTMAP_TABLE else name for name in read],
        }
    )
    library = json.loads((OMOP / "sqlqueries" / library_file).read_text(encoding="utf-8"))
    document = {
        "compose": 3,
        "name": title,
        "description": library.get("description") or title,
        "nodes": nodes,
        # The concept map's provenance: where the translations come from, never fetched by a node. The
        # app resolves the loaded data's codes against it and materialises `concept_map_translations`.
        "source": omop.concept_source_declaration(pin),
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
