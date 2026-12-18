# Rules — Operations layer and MCP

Rules a maintainer must keep, moved VERBATIM from `fhir4ds/operations/AGENTS.md`. Each entry keeps its id
(`OP###`) so older notes that cite a section still resolve.
Not auto-loaded into any agent's context; the package `AGENTS.md` links here.

| id | title | package |
|---|---|---|
| OP001 | fhir4ds.operations + fhir4ds.mcp — AGENTS.md | fhir4ds/operations/AGENTS.md |
| OP006 | Validation | fhir4ds/operations/AGENTS.md |
| OP008 | Step 0 + Tier A + selftest (capped like every DuckDB-touching suite) | fhir4ds/operations/AGENTS.md |
| OP009 | Tier B: WITHOUT the cap (chromium cannot start under `ulimit -v`), light | fhir4ds/operations/AGENTS.md |
| OP010 | The reference macro bundle is generated; after changing any macro body: | fhir4ds/operations/AGENTS.md |

<a id="OP001"></a>

# fhir4ds.operations + fhir4ds.mcp — AGENTS.md


<a id="OP006"></a>

## Validation

```bash
python3 -m pytest fhir4ds/operations/tests fhir4ds/cli/tests fhir4ds/mcp/tests -q
```

MCP tests skip cleanly when the optional `mcp` package is absent
(`pytest.importorskip`).


<a id="OP008"></a>

# Step 0 + Tier A + selftest (capped like every DuckDB-touching suite)
PYTHONPATH=$PWD bash scripts/capped.sh 16 8 python3 -m pytest \
  fhir4ds/operations/tests/test_wasm_surface_parity.py \
  fhir4ds/operations/tests/test_wasm_parity_step0.py \
  fhir4ds/operations/tests/test_wasm_parity_tier_a.py \
  fhir4ds/operations/tests/test_wasm_parity_selftest.py -q -p no:cacheprovider

<a id="OP009"></a>

# Tier B: WITHOUT the cap (chromium cannot start under `ulimit -v`), light
PYTHONPATH=$PWD python3 -m pytest fhir4ds/operations/tests/test_wasm_parity_tier_b.py -q
python3 -m fhir4ds.operations.tests.wasm_parity.report [--suite cql] [--tier-b]

<a id="OP010"></a>

# The reference macro bundle is generated; after changing any macro body:
PYTHONPATH=$PWD python3 -m fhir4ds.operations.tests.wasm_parity.macro_bundle --check   # CI default
PYTHONPATH=$PWD python3 -m fhir4ds.operations.tests.wasm_parity.macro_bundle --write   # regenerate
FHIR4DS_WASM_NODE_MODULES=<checkout root> PYTHONPATH=$PWD python3 -m \
  fhir4ds.operations.tests.wasm_parity.macro_bundle --capture-browser               # after a bundle rebuild

