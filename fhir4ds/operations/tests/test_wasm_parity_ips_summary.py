"""IPS ``$summary`` on REAL duckdb-wasm: the composer and the views, replayed in a browser.

The simulated browser surface (Tier A) proves the contract on desktop DuckDB with the x86
bundles. It cannot see the engine. This is the real thing: headless chromium, duckdb-wasm,
the SHIPPED wasm extension bundles and the shipped macro bundle.

What runs in the browser is exactly what runs on desktop, statement for statement:

* the grouping library's assignment over the official example documents' resources;
* the composer, whose document must be IDENTICAL to the desktop's;
* all 22 IPS views and the 4 queries (from the same composition plan the runner uses),
  reading those documents back: no structural finding, no unresolved reference.

Values cross to the browser as text, so bound parameters are inlined as literals here; the
desktop side binds them. That is the only difference, and it is in the harness.
"""

from __future__ import annotations

import json

import fhir4ds
from fhir4ds.cql import FHIRDataLoader
from fhir4ds.operations.tests.wasm_parity.tier_c import _literal
from fhir4ds.viewdef import ips_summary as summary
from fhir4ds.viewdef.ips_runner import IPS_DIR, MANIFEST
from fhir4ds.viewdef.runner import build_composition_plan

TIMESTAMP = "2026-12-11T00:00:00Z"
PERIOD = {"period_start": "1027-01-01", "period_end": "2026-12-31"}
PARAMS = {"timestamp": TIMESTAMP, "language": summary.DEFAULT_LANGUAGE, "title": summary.DEFAULT_TITLE}
OFFICIAL = [
    json.loads(line)
    for line in (IPS_DIR / "demo" / "resources.ndjson").read_text().splitlines()
    if line.strip()
]


def _inline(sql: str, values: list[str]) -> str:
    """Put bound values back as literals: a browser job takes text, not parameters."""
    out: list[str] = []
    idx = 0
    n = len(sql)
    i = 0
    while i < n:
        ch = sql[i]
        if ch == "'":
            start = i
            i += 1
            while i < n:
                if sql[i] == "'":
                    i += 1
                    if i < n and sql[i] == "'":
                        i += 1
                    else:
                        break
                else:
                    i += 1
            out.append(sql[start:i])
            continue
        if ch == '"':
            start = i
            i += 1
            while i < n:
                if sql[i] == '"':
                    i += 1
                    if i < n and sql[i] == '"':
                        i += 1
                    else:
                        break
                else:
                    i += 1
            out.append(sql[start:i])
            continue
        if ch == "-" and i + 1 < n and sql[i + 1] == "-":
            end = sql.find("\n", i)
            end = n if end == -1 else end
            out.append(sql[i:end])
            i = end
            continue
        if ch == "/" and i + 1 < n and sql[i + 1] == "*":
            end = sql.find("*/", i + 2)
            end = n if end == -1 else end + 2
            out.append(sql[i:end])
            i = end
            continue
        if ch == "?":
            assert idx < len(values), "more ? placeholders than bound values"
            out.append(_literal(values[idx]))
            idx += 1
            i += 1
            continue
        out.append(ch)
        i += 1
    assert idx == len(values), f"expected {len(values)} ? placeholders, found {idx}"
    return "".join(out)


def _cell(result: dict) -> str:
    """The single value of a single-column, single-row result: cells cross as [type, text]."""
    rows = result["rows"]
    assert result["ok"] and len(rows) == 1, result
    return next(iter(rows[0].values()))[1]


def _library_statements() -> list[tuple[str, str]]:
    """Every view and query of the IPS library, as the runner creates them and in its order.

    A plan step for a view names its file; the runner generates that view's SQL from the
    file, so the same function is used here. A step for a SQLQuery carries its SQL.
    """
    from fhir4ds.viewdef.runner import generate_view_sql

    plan = build_composition_plan(MANIFEST)
    vd_dir = MANIFEST.parent
    out = [("ddl ips", f"CREATE SCHEMA IF NOT EXISTS {plan['schema']}")]
    for step in plan["steps"]:
        if step["type"] == "sqlquery":
            sql = step["sql"]
        else:
            sql = generate_view_sql(vd_dir / f"{step['stem']}.json", "resources", view_schema=plan["schema"])
        out.append((step.get("name") or step.get("table"),
                    f"CREATE OR REPLACE VIEW {step['table_sql']} AS {sql}"))
    return out


def _document_statements(document: dict) -> list[tuple[str, str]]:
    """Insert the document's resources, build the assignment, compose. One patient each."""
    name = document["id"]
    connection = fhir4ds.create_connection(valueset_cache=summary.ips_valueset_cache())
    FHIRDataLoader(connection).load_resources([entry["resource"] for entry in document["entry"]])
    out = []
    for row in connection.execute(
        "SELECT id, resourceType, CAST(resource AS VARCHAR), patient_ref FROM resources"
    ).fetchall():
        out.append((f"ins {name}", "INSERT INTO resources VALUES ("
                   + ", ".join(_literal(value) for value in row) + ")"))
    assignment_sql, assignment_values = summary._bind(summary._assignment_sql(), **PERIOD)
    out.append((f"assignment {name}", "CREATE OR REPLACE TABLE ips_summary.assignment AS "
               + _inline(assignment_sql, assignment_values)))
    return out


def _composer_sql_inlined() -> str:
    """The composer's SELECT, with the bound values inlined, yielding (patient_id, bundle)."""
    sql, values = summary._bind(summary._composer_sql(), **PARAMS)
    return _inline(sql, values)


def _desktop_documents() -> dict[str, str]:
    """What desktop composes for each official document, as canonical JSON text."""
    out = {}
    for document in OFFICIAL:
        connection = fhir4ds.create_connection(valueset_cache=summary.ips_valueset_cache())
        FHIRDataLoader(connection).load_resources([entry["resource"] for entry in document["entry"]])
        bundle = summary.compose(connection, timestamp=TIMESTAMP)[0].bundle
        out[document["id"]] = json.dumps(bundle, sort_keys=True)
    return out


def test_composer_and_views_agree_with_desktop_on_real_duckdb_wasm(wasm_real):
    expected = _desktop_documents()
    composer = _composer_sql_inlined()

    statements: list[tuple[str, str]] = [
        ("ddl resources", "CREATE TABLE resources (id VARCHAR, resourceType VARCHAR, resource JSON, patient_ref VARCHAR)"),
        ("ddl valueset_codes", 'CREATE TABLE valueset_codes (valueset_url VARCHAR, "system" VARCHAR, code VARCHAR)'),
        ("ddl ips_summary", "CREATE SCHEMA IF NOT EXISTS ips_summary"),
    ]
    codes = 0
    for url, pairs in sorted(summary.ips_valueset_cache().items()):
        for system, code in sorted(pairs):
            codes += 1
            statements.append(("vs", "INSERT INTO valueset_codes VALUES ("
                               + ", ".join(_literal(v) for v in (url, system, code)) + ")"))
    # The scalar call must be consumed: DuckDB prunes a projection nobody reads.
    warm_at = len(statements)
    statements.append(("warm", 'SELECT CAST(sum(CASE WHEN cql_valueset_cache_add(valueset_url, "system", "code") '
                               'IS NOT NULL THEN 1 ELSE 0 END) AS VARCHAR) FROM valueset_codes'))
    statements.extend(_library_statements())

    # Each official document is composed on its own: the assignment is per document, so the
    # resources of one are removed before the next is inserted.
    compose_at: dict[str, int] = {}
    findings_at: dict[str, int] = {}
    for document in OFFICIAL:
        name = document["id"]
        statements.extend(_document_statements(document))
        compose_at[name] = len(statements)
        statements.append((f"compose {name}",
                           "SELECT CAST(bundle AS VARCHAR) FROM (" + composer + ") AS _composed"))
        # read it back: the composed document becomes a Bundle row, and the views judge it
        statements.append((f"load {name}", "INSERT INTO resources "
                       "SELECT 'ips-' || patient_id, 'Bundle', CAST(bundle AS JSON), NULL "
                       "FROM (" + composer + ") AS _composed"))
        findings_at[name] = len(statements)
        statements.append((f"findings {name}", "SELECT CAST(count(*) AS VARCHAR) FROM ips.ips_conformance"))
        statements.append((f"unresolved {name}", "SELECT CAST(count(*) AS VARCHAR) FROM ips.ips_section_content "
                       "WHERE resource_key IS NULL"))
        statements.append((f"reset {name}", "DELETE FROM resources; DROP TABLE ips_summary.assignment"))

    results = wasm_real.run(statements)
    failed = [(label, result.get("error")) for (label, _), result in zip(statements, results, strict=True)
              if not result.get("ok")]
    assert not failed, failed[:4]

    assert _cell(results[warm_at]) == str(codes), \
        "the ValueSet cache was not seeded: every membership check would answer false"

    for document in OFFICIAL:
        name = document["id"]
        got = json.dumps(json.loads(_cell(results[compose_at[name]])), sort_keys=True)
        assert got == expected[name], f"{name}: the browser composed a different document"
        assert _cell(results[findings_at[name]]) == "0", f"{name}: the browser's views found a structural problem"
        assert _cell(results[findings_at[name] + 1]) == "0", f"{name}: an entry did not resolve in the browser"
