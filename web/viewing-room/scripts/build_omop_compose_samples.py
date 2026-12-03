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

Usage (from ``web/viewing-room``)::

    python3 scripts/build_omop_compose_samples.py           # write
    python3 scripts/build_omop_compose_samples.py --check   # exit 1 on any diff

No third-party import; nothing is imported from ``fhir4ds`` (the two name
rules of ``fhir4ds.viewdef.runner`` are re-implemented below in a few lines,
so regenerating a sample never depends on the package being importable).
"""

from __future__ import annotations

import base64
import json
import re
import sys
from pathlib import Path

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


def build_sample(slug: str, library_file: str) -> tuple[dict, bytes]:
    """The composition document for one sample: its View nodes, then its Query node (v3, ``compose: 3``)."""
    tables = _tables()
    library_id, title, sql = _library_sql(library_file)
    read = _read_tables(sql, tables, slug)
    nodes: list[dict] = []
    for table in read:
        if not SQL_NAME.match(table):
            raise SystemExit(
                f"build_omop_compose_samples: the table name {table!r} is not a sql-name; the generator never rewrites it "
                "(the SQL rewrite must match the label exactly)."
            )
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
    document = {"compose": 3, "name": title, "description": library.get("description") or title, "nodes": nodes}
    return document, (json.dumps(document, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def build_all() -> dict[Path, bytes]:
    return {SAMPLES / slug / "compose.json": build_sample(slug, library_file)[1] for slug, _table, library_file in TARGETS}


def main(argv: list[str]) -> int:
    check = argv[1:] == ["--check"]
    if argv[1:] not in ([], ["--check"]):
        print(__doc__, file=sys.stderr)
        return 2
    if not OMOP.is_dir():
        print(f"build_omop_compose_samples: the wheel source is not at {OMOP}", file=sys.stderr)
        return 1
    written = 0
    for path, content in build_all().items():
        if len(content) > MAX_SAMPLE_BYTES:
            raise SystemExit(f"build_omop_compose_samples: {path.name} would be {len(content)} bytes (> {MAX_SAMPLE_BYTES}); no data may ride along in a sample")
        current = path.read_bytes() if path.exists() else None
        if current == content:
            print(f"unchanged  {path.relative_to(SAMPLES)}")
            continue
        if check:
            print(f"DIFFERS    {path.relative_to(SAMPLES)} (run scripts/build_omop_compose_samples.py)")
            written += 1
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        print(f"wrote      {path.relative_to(SAMPLES)}")
    return 1 if check and written else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
