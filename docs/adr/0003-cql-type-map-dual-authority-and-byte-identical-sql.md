# 0003. The CQL type map has two authorities that may diverge, and it must not change generated SQL

**Status:** accepted (historical decision, extracted from the root AGENTS.md on 2026-12-18)

## Context

The CQL type system campaign (v0.0.16, 2026-09-20) needed richer type information for the translator without breaking the SQL that existing lowering code produces. The frozen lowering classifiers and a new type-map builder give different answers for some expressions, and forcing them to agree would have changed generated SQL.

## Decision

- Two type authorities coexist on purpose. `TypeMapBuilder` in `translator/type_map.py` is the authority behind the facade; `infer_cql_type_compat` in the same module is a verbatim port of the legacy inference that `_infer_cql_type` delegates to. They intentionally diverge (for example uncertainty families map to `Any`, `Sum(List<Quantity>)` maps to `Quantity`, dotted cast names become bare).

- Generated SQL must stay byte-identical: the builder runs after lowering, attaches types through one additive field `DefinitionMeta.cql_type_ref`, and never back-fills `cql_type`, which about 40 lowering sites read.

- Serialization is metadata-first: known `cql_type_ref` is trusted, and runtime inference runs only on `Any` values or to rescue a would-crash case with a typed `CQLFacadeError`.

## Consequences

- Do not "unify" the two authorities unless the frozen lowering classifiers are deleted in the same change; `test_type_map_differential_drift_tripwire` pins the allowed differences.

- Any change in `type_map.py` requires re-running the DQM-47 baseline compare (`.temp/typemap/compare_baseline.py`, CTE-order-normalised digests, because raw sha256 drifts across processes).

- `CQLServerConfig.metadata_first_serialization=False` restores the legacy reconcile behaviour.

- A backlog of 97 defines typed `Any` on DQM-47 is the known frontier for further type-map work.

## Source (verbatim)

<a id="S093"></a>

## v0.0.16 CQL Type System Campaign (2026-09-20, feature_implementation)

Option A landed (FDD: fhir4ds-private/docs/architecture/plans/FEATURE_CQL_TYPE_SYSTEM.md —
read §7 Implementation Record for as-built details and the REV-002 sunset
ledger). Durable doctrines:

- **Type-map dual-authority**: `TypeMapBuilder` (translator/type_map.py) is
  the FACADE authority; `infer_cql_type_compat` in the same module is the
  VERBATIM legacy port that `_infer_cql_type` (inference.py) delegates to —
  they INTENTIONALLY diverge (uncertainty family→Any, power int rules,
  Sum(List<Quantity>)→Quantity, dotted cast names→bare, identifier order;
  full allowlist documented in the tripwire test). Never "unify" them
  without deleting the frozen lowering classifiers in the same change —
  `test_type_map_differential_drift_tripwire` pins the boundary.
- **Byte-identical SQL invariant**: the builder attaches AFTER lowering
  (`translate_library()` end) via ONE additive `DefinitionMeta.cql_type_ref`
  field; `cql_type` is NEVER back-filled (~40 lowering sites read it). Any
  type_map.py change must re-run the DQM-47 baseline compare
  (.temp/typemap/compare_baseline.py; CTE-order-normalized digests — raw
  sha256 drifts across processes because CTE emission order is
  nondeterministic).
- **Facade metadata-first contract**: known cql_type_ref metadata is
  trusted; runtime inference only on Any (silent) or would-crash rescue
  (failure-driven — typed CQLFacadeErrors, NOT mismatch-driven; recursive
  per serialize_value level; WARNING log names both types = gap backlog).
  String runtime never rescues (VARCHAR-transport doctrine). Rollback flag:
  `CQLServerConfig.metadata_first_serialization=False` restores legacy
  reconcile verbatim.
- **97-define Any backlog** (Property 48, Query 44, Binary 4, Identifier 1
  on DQM-47) is the known gap frontier for future type-map work.
