# 0009. A join product is bounded and named, never an OOM

**Status:** accepted (v0.0.28 QA-06-003, 2026-12-06; extracted from `fhir4ds/sqlquery/AGENTS.md` on 2026-12-18)

## Context

A `joins[].view` whose ON key is not unique multiplies rows. That is correct relational semantics, but nothing bounded it: one 125,000-row view joined to a second gave 31.25M rows and a third exhausted memory with `duckdb.OutOfMemoryException` after 63 s, naming no node, no join and no cause. The apps' 5,000-row cap bounds only the final select.

## Decision

- `DEFAULT_MAX_VIEW_ROWS` (100,000) is the bound, configurable per runner or plan and disableable with `None`. After creating a view that DECLARES joins, `execute` runs `PlannedView.row_count_sql(limit)`, a count that stops at `limit + 1`, and raises `SQLQueryRowLimitError` naming the view, its join targets, the rows observed and the cap.
- A view that declares no joins is never counted. The app applies the same bound at CREATE from the plan's `row_count_sql` / `max_view_rows`.

## Consequences

- The value sits far above a normal composition and below the measured 125,000-row view: a 200,000-resource view without joins is untouched, a 500-patient join that produces 125,000 rows is refused.
- `SQLQueryRowLimitError` subclasses `SQLQueryMaterializationError`, so existing handlers still catch it.
- Carded boundary, not covered: the bound is per VIEW, so a product that explodes only in the Query body's own join is not caught.

## Source (verbatim)

Source text of section `SQ016` of the package `AGENTS.md`, kept exactly as written.

## A join product is bounded and named, never an OOM (v0.0.28 QA-06-003)

A `joins[].view` whose ON key is not unique multiplies every row of the consuming
view by the number of target rows sharing that key. That is correct relational
semantics, so the plan does not forbid it — but nothing bounded it: one view of
125,000 rows joined to a second gave 31.25M rows, a third exhausted memory, and
the failure was `duckdb.OutOfMemoryException: Failed to allocate block` after
63 s, naming no node, no join and no cause. The apps' 5,000-row cap bounds only
the FINAL select; the product is built before it.

`DEFAULT_MAX_VIEW_ROWS` (100,000 — 20x the apps' 5,000-row result cap, and below the
125,000-row View the finding measured; configurable: `SQLQueryRunner(
max_view_rows=…)`, `plan_sqlquery(…)`, `None` disables) is the bound. After
creating a view that DECLARES joins, `execute` runs
`PlannedView.row_count_sql(limit)` — a count that STOPS at `limit + 1`, so the
check costs at most the bound's rows even when the view would produce tens of
millions — and raises `SQLQueryRowLimitError` (a `SQLQueryMaterializationError`,
so existing handlers still catch it) naming the view, its join targets, the rows
observed and the cap, with the cause in a user's words and what to change.

Why a bound so far above a normal composition yet below that View: a View over
200,000 RESOURCES (no joins) is untouched — bounding it would refuse the case the
same scale pass measured as GOOD (35 MB, 11 ms) — while 125,000 rows out of a
500-patient join is multiplication nobody asked for. A view that declares NO
joins is never counted at all. The app applies the same bound at CREATE
from the plan's `row_count_sql` / `max_view_rows` (`composeSteps.ts`
`assertRowBound`).

BOUNDARY (carded): the bound is per VIEW. A composition that joins several views
that are each under it, and explodes only in the Query body's own join, is not
caught by this — that product is the engine's and the author's raw SQL. The
detector for it is a join-key uniqueness check at plan time (count rows vs
distinct keys on the target), which needs its own cost decision.
