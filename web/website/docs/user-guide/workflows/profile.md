---
id: profile
title: Workload Profiler
sidebar_label: Workload profiler
description: "Record one CQL evaluation as a versioned profile with fhir4ds profile: where the time goes, which CQL definition each CTE belongs to, and what ran on which engine."
---

# Workload Profiler

`fhir4ds profile` records **one** evaluation of a CQL library on a dataset as a
versioned JSON profile: stage timings (parse, metadata, SQL generation,
prepare, warm-up and timed executions), operator families and top nodes from
`EXPLAIN ANALYZE`, which CQL definition each CTE belongs to, which engine ran
each function the statement uses, input sizes, memory, and a digest of the
result. It executes the statement as the translator wrote it and changes
nothing in it (ADR 0014). It is a diagnostic, not an optimizer.

Every number carries a `status` (`measured` or `unavailable`) and a `source`;
nothing is reported as zero when it could not be measured. The profile also
lists its own limitations, and the report prints them.

## 1. Capture

```bash
# a measure fixture of a conformance suite
fhir4ds profile run --suite qi-core-2025 --measure CMS124 --repeats 5 --output cms124.json

# your own library on a snapshot database
fhir4ds profile run --snapshot snapshot.duckdb --workload-id cms124 \
        --population "Initial Population=Initial Population" --include-dir cql/ \
        --valuesets valuesets/ library.cql --output profile.json
```

The snapshot is opened read-only; `--source-table` names the table in its main
schema (`resources` by default). `--engine native|fallback` selects the engine
(two engines are two invocations). `--repeats` defaults to 5; `0` plans and
stops; `--translate-only` implies 0 and is for a statement whose plan stage is
itself slow. A failure during the capture is recorded in the profile, not
raised. Captures run one at a time on a connection.

## 2. Compare

```bash
fhir4ds profile compare before.json after.json --out compare/
```

Writes `compare.json` and `compare.md`. It refuses (exit `2`, nothing written)
profiles of another schema major version or another workload identity, and
profiles whose **inputs** differ (source relation content, loaded terminology,
patient scope, library texts, suite fixture). It decides whether the **results
are equivalent** before any cost is compared and prints no cost table when they
are not (exit `1`). A differing workload version, engine or setting is a
warning in the header.

## 3. Report

```bash
fhir4ds profile report profile.json --output-dir report/
```

Writes Markdown and one self-contained `index.html` (every value from the CQL
escaped).

## Exit codes

| Code | Meaning |
|------|---------|
| `0` | The capture, comparison or report completed. |
| `1` | `run`: the statement failed — the artifact is still written, the failure recorded and every later figure `unavailable`. `compare`: the results are not equivalent, or a profile is not comparable (a capture error, an incomplete execute stage, a plan-only or translate-only profile). |
| `2` | Invalid input: profiles of another workload in `compare`, or `--translate-only` with `--repeats` other than 0. |

## Python API

`fhir4ds.profile.capture.capture_profile` is the entry point (not re-exported
from the package root); see [`fhir4ds.profile`](/docs/api-reference/profile/).
