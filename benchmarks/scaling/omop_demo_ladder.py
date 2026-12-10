#!/usr/bin/env python3
"""OMOP v5.5 composition ladder over the shipped DEMO bundle (v0.0.29 redesign).

The pre-0.0.29 ladder (``benchmarks/baselines/omop_v55_2026.{json,md}``,
kept as ``*_pre_reduction.*``) replicated the 10-resource demo bundle and
recorded a 4,160x fan-out at 200x, because the shipped library then fanned
every event across the flattened ConceptMap and never reduced.  Since the
0.0.29 reduction (``QUALIFY ROW_NUMBER() OVER (PARTITION BY the event key)``
in the reducing SQLQueries) the library EXPLODES each event's codings and
REDUCES back to one row per event, so that ladder cannot be reproduced: it
measured a different algorithm.

This harness re-takes the ladder on the CURRENT library, at the demo bundle's
replica rungs (1x / 45x / 182x, i.e. ~10 / ~500 / ~2,000 staged resources —
the demo bundle is 11 resources, so the exact staged count is reported rather
than forced).

Per rung it records:
  * resources_staged, composition_ms (create_omop_views), vd_generation_ms
  * query_all_tables_ms (sum of one CTAS per final OMOP table)
  * per-table exec ms AND per-table row count  <- the headline: the row
    change is the SHAPE of the new design
  * for each reducing table: source-view rows (exploded, one row per coding)
    vs final rows (reduced, one row per event)

It also measures ONE reducing table (condition_occurrence) WITH and WITHOUT
its reduction by rewriting the Query body to read the exploded ``keyed`` CTE
instead of the ``winner`` CTE — same corpus, same engine, so the difference
is the reduction's own cost.

Emitted result JSONs go to ``benchmarks/scaling/results/omop-demo/`` (a NEW
directory; the historical ``results/omop/`` artifacts are left alone).

  python3 benchmarks/scaling/omop_demo_ladder.py                # full run
  python3 benchmarks/scaling/omop_demo_ladder.py --replicas 1   # one rung
"""
from __future__ import annotations

import argparse
import copy
import json
import re
import sys
import time
from pathlib import Path

BENCHMARKS_DIR = Path(__file__).resolve().parent.parent
PROJECT_ROOT = BENCHMARKS_DIR.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

OMOP_DIR = PROJECT_ROOT / "fhir4ds" / "viewdef" / "resources" / "omop"
DEMO_BUNDLE = OMOP_DIR / "demo" / "resources.ndjson"
RESULTS_DIR = BENCHMARKS_DIR / "scaling" / "results" / "omop-demo"

FINAL_TABLES = [
    "person", "visit_occurrence", "condition_occurrence",
    "procedure_occurrence", "drug_exposure", "device_exposure",
    "measurement", "observation", "death",
]

# Source ViewDefinitions whose per-coding explosion we compare against the
# reduced final table.  Only the reducing tables that are single-arm matter:
# drug_exposure unions five arms, so its exploded count is not one view.
REDUCTION_PAIRS = {
    "condition_occurrence": "condition-occurrence-source-view",
    "procedure_occurrence": "procedure-occurrence-source-view",
    "measurement": "measurement-source-view",
    "observation": "observation-source-view",
}

REF_RE = re.compile(
    r"^(?:[A-Za-z]+/)?(Patient|Encounter|Condition|Procedure|Observation|"
    r"MedicationRequest|MedicationDispense|MedicationStatement|Immunization|"
    r"Medication|Practitioner|Organization|Device|Specimen|DiagnosticReport)"
    r"/([A-Za-z0-9.-]+)$"
)
URN_RE = re.compile(r"^urn:uuid:([A-Za-z0-9.-]+)$")


def load_demo():
    return [json.loads(line) for line in DEMO_BUNDLE.read_text().splitlines()
            if line.strip()]


def _rebase(node, suffix: str):
    """Append `suffix` to every resource id and every reference's id tail."""
    if isinstance(node, dict):
        out = {}
        for k, v in node.items():
            if k == "id" and isinstance(v, str):
                out[k] = f"{v}{suffix}"
            elif k == "reference" and isinstance(v, str):
                m = REF_RE.match(v)
                if m:
                    out[k] = f"{m.group(1)}/{m.group(2)}{suffix}"
                else:
                    m = URN_RE.match(v)
                    out[k] = f"urn:uuid:{m.group(1)}{suffix}" if m else v
            else:
                out[k] = _rebase(v, suffix)
        return out
    if isinstance(node, list):
        return [_rebase(v, suffix) for v in node]
    return node


def build_corpus(replicas: int):
    demo = load_demo()
    resources = []
    for k in range(replicas):
        if k == 0:
            resources.extend(copy.deepcopy(r) for r in demo)
        else:
            resources.extend(_rebase(copy.deepcopy(r), f"-r{k}")
                             for r in demo)
    return resources


def load_connection(resources):
    import fhir4ds
    con = fhir4ds.create_connection()
    con.execute("CREATE TABLE resources (resource JSON)")
    con.execute("INSERT INTO resources SELECT unnest(CAST(? AS JSON[]))",
                [[json.dumps(r, separators=(",", ":")) for r in resources]])
    return con


def ctas(con, sql_from: str, label: str, reps: int = 1) -> dict:
    times, rows = [], 0
    for _ in range(reps):
        con.execute("DROP TABLE IF EXISTS _bench_result")
        t0 = time.perf_counter()
        con.execute(f"CREATE TABLE _bench_result AS SELECT * FROM {sql_from}")
        times.append(round((time.perf_counter() - t0) * 1000, 1))
        rows = con.execute("SELECT count(*) FROM _bench_result").fetchone()[0]
    con.execute("DROP TABLE IF EXISTS _bench_result")
    return {"exec_ms": times,
            "exec_ms_median": sorted(times)[len(times) // 2],
            "rows": rows, "label": label}


def vd_generation_ms() -> dict:
    from fhir4ds.viewdef.runner import generate_view_sql
    out = {}
    for p in sorted(OMOP_DIR.glob("*.json")):
        if p.name in ("manifest.json", "conceptmap-supplements.json",
                      "vocabulary.json"):
            continue
        t0 = time.perf_counter()
        generate_view_sql(p, "resources")
        out[p.stem] = round((time.perf_counter() - t0) * 1000, 1)
    return out


def decoded_sql(stem: str) -> str:
    from fhir4ds.sqlquery.parser import parse_library
    lib_dict = json.loads((OMOP_DIR / "sqlqueries" / f"{stem}.json").read_text())
    return parse_library(lib_dict).content[0].data


def strip_reduction(sql: str) -> str:
    """Rewrite a reducing Query so it reads the exploded `keyed` CTE instead
    of the `winner` CTE — i.e. the SAME query without its reduction.

    The Query shape is `WITH map AS (...), vocabulary AS (...), joined AS
    (...), keyed AS (...), winner AS (SELECT * FROM keyed QUALIFY ROW_NUMBER()
    OVER (...) = 1) SELECT ... FROM winner AS w`.  Deleting the winner CTE and
    pointing the outer SELECT at `keyed` yields one row per exploded coding.
    """
    m = re.search(r"winner\s+AS\s+\(", sql)
    if not m:
        raise ValueError("query has no `winner` reduction CTE")
    start = m.start()
    # reach back over the separating comma + whitespace
    j = start - 1
    while j >= 0 and sql[j] in " \t\r\n":
        j -= 1
    if j >= 0 and sql[j] == ",":
        start = j
    open_i = m.end() - 1
    depth = 0
    for i in range(open_i, len(sql)):
        if sql[i] == "(":
            depth += 1
        elif sql[i] == ")":
            depth -= 1
            if depth == 0:
                close_i = i
                break
    else:  # pragma: no cover - malformed SQL
        raise ValueError("unbalanced winner CTE")
    rewritten = sql[:start] + sql[close_i + 1:]
    rewritten = re.sub(r"\bFROM winner AS w\b", "FROM keyed AS w", rewritten)
    if "winner" in rewritten:
        raise ValueError("could not remove every winner reference")
    return rewritten


def reduction_cost(con, table: str, reps: int) -> dict:
    """One reducing table WITH and WITHOUT its reduction."""
    stem = f"{table.replace('_', '-')}-omop"
    sql = decoded_sql(stem)
    bare = strip_reduction(sql)
    with_rec = ctas(con, f'omop."{table}"', f"{table}: reduced", reps)
    t0 = time.perf_counter()
    con.execute("CREATE TABLE _bench_result AS " + bare)
    bare_ms = round((time.perf_counter() - t0) * 1000, 1)
    bare_rows = con.execute("SELECT count(*) FROM _bench_result").fetchone()[0]
    con.execute("DROP TABLE _bench_result")
    return {
        "table": table,
        "sqlquery": stem,
        "reduced": with_rec,
        "exploded": {"exec_ms": [bare_ms], "exec_ms_median": bare_ms,
                     "rows": bare_rows, "label": f"{table}: no reduction"},
        "fan_out": round(bare_rows / with_rec["rows"], 3)
        if with_rec["rows"] else None,
        "overhead_ms": round(with_rec["exec_ms_median"] - bare_ms, 1),
    }


def run_rung(replicas: int, reps: int, labor: bool, write: bool = True) -> dict:
    resources = build_corpus(replicas)
    con = load_connection(resources)
    from fhir4ds.viewdef.omop_runner import create_omop_views

    gen_ms = vd_generation_ms()
    t0 = time.perf_counter()
    views = create_omop_views(con, "resources")
    compose_ms = round((time.perf_counter() - t0) * 1000, 1)

    final, source_rows = {}, {}
    for table in FINAL_TABLES:
        final[table] = ctas(con, f'omop."{table}"', table, reps)
    query_all_ms = round(
        sum(v["exec_ms_median"] for v in final.values()), 1)

    for table, stem in REDUCTION_PAIRS.items():
        view_name = stem.replace("-view", "").replace("-", "_")
        rec = ctas(con, f'omop."{view_name}"', f"{stem} (exploded)", 1)
        source_rows[table] = {"source_view": view_name,
                              "rows_exploded": rec["rows"],
                              "rows_reduced": final[table]["rows"]}

    cost = reduction_cost(con, "condition_occurrence", max(reps, 3)) if labor \
        else None
    con.close()

    rec = {
        "replicas": replicas,
        "resources_staged": len(resources),
        "reps": reps,
        "views_created": len(views),
        "vd_generation_ms_15_views": round(sum(gen_ms.values()), 1),
        "composition_ms": compose_ms,
        "query_all_tables_ms": query_all_ms,
        "tables": {t: final[t] for t in FINAL_TABLES},
        "total_rows": sum(v["rows"] for v in final.values()),
        "exploded_vs_reduced": source_rows,
        "reduction_cost": cost,
    }
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    if write:
        (RESULTS_DIR / f"rung{len(resources)}.json").write_text(
            json.dumps(rec, indent=2))
    return rec


def reduction_labor(events: int, codings: int, reps: int = 3) -> dict:
    """Reduce with and without the reduction on a SYNTHETIC multi-coding
    corpus of the SAME shape (one Condition per event, `codings` codings
    each), so the fan-out is known and controlled.  The demo bundle carries
    two codings per condition, which is too small to read the reduction's
    cost against."""
    demo = load_demo()
    conceptmap = [r for r in demo if r["resourceType"] == "ConceptMap"]
    systems = [
        ("http://hl7.org/fhir/sid/icd-10-cm", "I10"),
        ("http://snomed.info/sct", "38341003"),
        ("http://snomed.info/sct", "59621000"),
        ("http://hl7.org/fhir/sid/icd-10-cm", "I11.9"),
        ("http://snomed.info/sct", "1201005"),
    ]
    # `codings` DISTINCT codings per event: the first two are the demo's
    # mapped codes, the rest are unmapped filler that still explodes and
    # still participates in the reduction's partition/ordering.
    def codings_for(n: int):
        out = list(systems[:n])
        for j in range(len(out), n):
            out.append(("http://snomed.info/sct", f"40{j:04d}009"))
        return out
    resources = list(conceptmap)
    for i in range(events):
        pid = f"lab-pat-{i}"
        resources.append({"resourceType": "Patient", "id": pid,
                          "gender": "female", "birthDate": "1970-01-01"})
        resources.append({
            "resourceType": "Condition", "id": f"lab-con-{i}",
            "subject": {"reference": f"Patient/{pid}"},
            "onsetDateTime": f"2024-01-{(i % 28) + 1:02d}T08:00:00Z",
            "code": {"coding": [{"system": s, "code": c}
                                for s, c in codings_for(codings)]},
        })
    con = load_connection(resources)
    from fhir4ds.viewdef.omop_runner import create_omop_views
    t0 = time.perf_counter()
    create_omop_views(con, "resources")
    compose_ms = round((time.perf_counter() - t0) * 1000, 1)
    rec = reduction_cost(con, "condition_occurrence", reps)
    con.close()
    return {"events": events, "codings_per_event": codings,
            "resources_staged": len(resources),
            "exploded_rows": events * codings,
            "composition_ms": compose_ms, **rec}


def capture_explain(con, sql: str, tag: str) -> dict:
    """EXPLAIN ANALYZE one statement into results/omop-demo/profiles/.

    These are the CURRENT (post-reduction) SQL texts and operator trees; the
    ones under results/omop/profiles/ are the pre-v0.0.29 artefacts.
    """
    prof_dir = RESULTS_DIR / "profiles"
    prof_dir.mkdir(parents=True, exist_ok=True)
    con.execute("SET enable_profiling='json'")
    try:
        rows = con.execute("EXPLAIN ANALYZE " + sql).fetchall()
    finally:
        con.execute("RESET enable_profiling")
    payload = json.loads(rows[0][1])

    def render(node, depth=0):
        lines = [f"{'  ' * depth}{node.get('operator_name') or '<root>'}"
                 f"  [{(node.get('operator_timing') or 0) * 1000:,.1f}ms]"
                 f" rows={node.get('operator_cardinality')}"]
        for ch in node.get("children") or []:
            lines.extend(render(ch, depth + 1))
        return lines

    (prof_dir / f"{tag}_profile.json").write_text(json.dumps(payload, indent=1))
    (prof_dir / f"{tag}_explain.txt").write_text(
        "\n".join(render(payload)) + "\n")
    return {"tag": tag, "latency_ms": round((payload.get("latency") or 0) * 1000, 1)}


def run_explain(replicas: int) -> dict:
    """Capture the current library's profile for one reducing table, with and
    without the reduction, at the given rung."""
    resources = build_corpus(replicas)
    con = load_connection(resources)
    from fhir4ds.viewdef.omop_runner import create_omop_views
    create_omop_views(con, "resources")
    reducer = decoded_sql("condition-occurrence-omop")
    reduced = capture_explain(con, reducer,
                              "current_condition_occurrence_reduced")
    exploded = capture_explain(con, strip_reduction(reducer),
                               "current_condition_occurrence_exploded")
    con.close()
    return {"resources_staged": len(resources),
            "profiles": [reduced, exploded]}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--replicas", default="1,45,182",
                    help="demo-bundle replica counts (1x=11 resources)")
    ap.add_argument("--reps", type=int, default=3)
    ap.add_argument("--no-labor", action="store_true")
    ap.add_argument("--labor-events", type=int, default=10000,
                    help="synthetic Condition events for the reduction-cost"
                         " curve (0 disables)")
    ap.add_argument("--labor-codings", default="1,5,20")
    ap.add_argument("--labor-only", action="store_true")
    ap.add_argument("--no-write", action="store_true",
                    help="do not overwrite ladder.json (spread runs)")
    ap.add_argument("--explain-replicas", type=int, default=0,
                    help="also capture current EXPLAIN ANALYZE profiles at "
                         "this rung (0 = skip)")
    args = ap.parse_args()

    out = []
    for replicas in ([] if args.labor_only
                     else [int(r) for r in args.replicas.split(",")]):
        print(f"\n=== rung {replicas}x ===", flush=True)
        rec = run_rung(replicas, args.reps, not args.no_labor,
                       write=not args.no_write)
        print(f"resources={rec['resources_staged']} "
              f"compose={rec['composition_ms']}ms "
              f"query_all={rec['query_all_tables_ms']}ms "
              f"rows={rec['total_rows']}", flush=True)
        for t in FINAL_TABLES:
            print(f"  {t}: {rec['tables'][t]['exec_ms_median']}ms "
                  f"rows={rec['tables'][t]['rows']}", flush=True)
        if rec["reduction_cost"]:
            c = rec["reduction_cost"]
            print(f"  reduction {c['table']}: exploded "
                  f"{c['exploded']['rows']} rows in "
                  f"{c['exploded']['exec_ms_median']}ms -> reduced "
                  f"{c['reduced']['rows']} rows in "
                  f"{c['reduced']['exec_ms_median']}ms "
                  f"(fan-out {c['fan_out']}x)", flush=True)
        out.append(rec)

    if out and not args.no_write:
        (RESULTS_DIR / "ladder.json").write_text(json.dumps(out, indent=2))
        print(f"\nwrote {RESULTS_DIR / 'ladder.json'}", flush=True)

    if args.labor_events > 0 and not args.no_labor:
        labor = []
        for codings in [int(c) for c in args.labor_codings.split(",")]:
            print(f"\n=== reduction cost: {args.labor_events:,} events x "
                  f"{codings} coding(s) ===", flush=True)
            rec = reduction_labor(args.labor_events, codings)
            labor.append(rec)
            print(f"  exploded {rec['exploded']['rows']:,} rows in "
                  f"{rec['exploded']['exec_ms_median']}ms -> reduced "
                  f"{rec['reduced']['rows']:,} rows in "
                  f"{rec['reduced']['exec_ms_median']}ms "
                  f"(fan-out {rec['fan_out']}x)", flush=True)
        (RESULTS_DIR / "reduction_cost.json").write_text(
            json.dumps(labor, indent=2))
        print(f"\nwrote {RESULTS_DIR / 'reduction_cost.json'}", flush=True)

    if args.explain_replicas > 0:
        print(f"\n=== EXPLAIN ANALYZE at {args.explain_replicas}x ===",
              flush=True)
        rec = run_explain(args.explain_replicas)
        (RESULTS_DIR / "explain.json").write_text(json.dumps(rec, indent=2))
        for p in rec["profiles"]:
            print(f"  {p['tag']}: latency {p['latency_ms']}ms", flush=True)



if __name__ == "__main__":
    main()
