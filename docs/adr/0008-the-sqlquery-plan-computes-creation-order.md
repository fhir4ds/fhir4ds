# 0008. The SQLQuery plan computes creation order; `views` stays in declaration order

**Status:** accepted (v0.0.28 QA-06-004, 2026-12-06; extracted from `fhir4ds/sqlquery/AGENTS.md` on 2026-12-18)

## Context

`CREATE OR REPLACE VIEW` binds its body immediately, so a document that declared a View before the View it joined could not be materialised, while the same two Libraries in the other order ran. `relatedArtifact` is the order the author picked dependencies in the composer, so the pick order decided whether a document was usable.

## Decision

- The dependence a join expresses is a fact about the document, so the plan computes it: `_declared_join_targets` reads the `joins[].view` names (structured joins only) and `_level_creation_order` returns a STABLE topological sort: a target before its consumer, unconstrained entries untouched.
- The rank travels as `PlannedView.create_order` (and `create_order` in the plan JSON); `execute`, `SQLQueryPlan.ddl` and `_plan_wide_tables` all apply it. A ring has no order that materialises it, so it keeps declaration order and the CREATE reports the relation it could not find.
- `views` does NOT move: it stays in declaration order, the fact `plan_sqlquery_parts` answers in request order and the browser cache is keyed on. Nothing reorders `relatedArtifact`.

## Consequences

- Both declaration orders answer identical rows; a ring fails loud instead of hanging or guessing.
- The browser applies the same rank (`inCreationOrder` in `web/shared/compose/composeSteps.ts`) so desktop and browser agree.
- Pinned by `fhir4ds/sqlquery/tests/test_creation_order_and_row_bound.py` and `web/viewing-room/tests/unit/composeCreationOrder.test.ts`.

## Source (verbatim)

Source text of section `SQ015` of the package `AGENTS.md`, kept exactly as written.

## Creation order — a join target is created before its consumer (v0.0.28 QA-06-004)

`CREATE OR REPLACE VIEW` binds its body immediately, so a document that
declares a View BEFORE the View it joins could not be materialised at all —
`CatalogException: Table with name lk0 does not exist` — while the same two
Libraries picked in the other order ran. `relatedArtifact` is the order the
author PICKED dependencies (`composeDocument.ts` builds it from `dependsOn`),
so the pick order decided whether a document was usable. That was the defect,
not the constraint.

The dependence a join expresses is a fact about the document, so the plan now
computes it:

* `_declared_join_targets(resolved)` reads the `joins[].view` names a
  ViewDefinition declares. Only structured joins count: a Library dependency's
  body is raw SQL, and scanning it for candidate labels would invent edges out
  of a column name that happens to match one.
* `_level_creation_order(labels, targets, tables)` resolves each target
  through the same relation map the generator used (both spellings, folded) and
  returns a STABLE topological sort: a target before its consumer, entries no
  edge constrains untouched. A RING (two views joining each other) has no order
  that materialises it, so the remainder keeps declaration order and the CREATE
  reports the relation it could not find — never a guess, never a hang.
* The rank travels as `PlannedView.create_order` (and `create_order` in the
  plan JSON). `execute` applies statements in rank order, `SQLQueryPlan.ddl` is
  emitted in it, and `_plan_wide_tables` computes the SAME ranks for
  `plan_sqlquery_parts` — a per-block cache answers in request order and still
  applies target-first. Views of one top-level entry share its rank, so a
  stable sort keeps a block contiguous and its dependencies first.
* `views` does NOT move: it stays in declaration order, which is the fact
  `plan_sqlquery_parts` answers in request order and the one the browser's cache
  is keyed on. `parts=[0..n-1]` concatenated still EQUALS
  `plan_sqlquery(...)["views"]` (pinned). Nothing reorders `relatedArtifact`.

`web/shared/compose/composeSteps.ts` applies the same rank
(`inCreationOrder`) before its create loop, so the browser and the desktop
runner agree. Pinned by
`fhir4ds/sqlquery/tests/test_creation_order_and_row_bound.py` (both declaration
orders answer identical rows through `ddl` replay and `execute`; a ring fails
loud) and `web/viewing-room/tests/unit/composeCreationOrder.test.ts`.
