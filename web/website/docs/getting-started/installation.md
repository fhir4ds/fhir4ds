---
id: installation
title: Installation
description: "Install FHIR4DS with pip — core engine, optional extras for measures, terminology, and MCP — plus native DuckDB extension setup."
---

# Installation

FHIR4DS is a suite of high-performance tools for FHIR data science. You can install the unified package or individual sub-packages depending on your needs.

## Prerequisites
- Python 3.10 or newer.
- DuckDB (installed automatically with `fhir4ds-v2`).

## Installing with pip

The PyPI package is named **`fhir4ds-v2`** and imports as `fhir4ds`:

```bash
pip install fhir4ds-v2
```

### Optional Dependencies

| Extra | Purpose |
|-------|---------|
| `[measures]` | pandas — `evaluate_measure` result DataFrames |
| `[hapi]` | HAPI PostgreSQL materialization worker (psycopg) |
| `[mongo]` | Mongo change-stream materialization worker (pymongo) |
| `[serve]` | `fhir4ds serve` HTTP surface (fastapi + uvicorn) |
| `[hf]` | Hub-backed publish store for the serve layer (huggingface-hub) |
| `[terminology]` | Terminology service integration (httpx + medterm4ds) |
| `[ner]` | Clinical notes NER cascade (medterm4ds[extraction]) |
| `[mcp]` | `fhir4ds-mcp` stdio server for agentic interfaces (MCP SDK 1.x) |

```bash
pip install "fhir4ds-v2[measures]"       # measure evaluation
pip install "fhir4ds-v2[serve]"          # FHIR R4 / SQL-on-FHIR HTTP API
pip install "fhir4ds-v2[hapi]"           # HAPI PostgreSQL worker
pip install "fhir4ds-v2[mongo]"          # Mongo change-stream worker
pip install "fhir4ds-v2[terminology]"    # terminology service integration
pip install "fhir4ds-v2[ner]"            # clinical notes NER pipeline
pip install "fhir4ds-v2[mcp]"            # MCP stdio server
```

### DuckDB 2.0 (default on Python 3.11+)

New installs pick the DuckDB line automatically: **Python 3.11+ gets
DuckDB 2.0.1** (measurably faster at population scale — up to ~10× on
large measures — with the validated planner tuning that
`fhir4ds.register()` applies automatically); **Python 3.10 gets DuckDB
1.5.6** (DuckDB 2.x wheels are cp311+ only).

**Supported DuckDB versions: 1.5.6 and 2.0.1 only** (since 0.0.31). The
native C++ engine is built per DuckDB release, and fhir4ds ships a binary for
exactly those two. The package's requirement names what each Python can
load: `duckdb>=2.0.1,<2.0.2` on Python 3.11+, and `duckdb>=1.5.6,<2` on
Python 3.10, where no 2.x wheel exists. That 1.5 bound is open: `pip` does
not stop a future 1.5.x patch from installing, and `register()` then raises.

If you run fhir4ds against any other DuckDB release, `fhir4ds.register()`
raises an error that names the supported versions:

```
RuntimeError: fhir4ds has no native engine for DuckDB 1.5.5: this release
bundles engines for DuckDB 1.5.6 and 2.0.1 only. ...
```

The fix is to move DuckDB to a supported version:

```bash
pip install --upgrade duckdb            # within a series, to its latest patch
```

To run anyway on the pure-Python engine (much slower), set
`FHIR4DS_ALLOW_PYTHON_FALLBACK=1`. fhir4ds then warns on every registration
that the override is active. Use it to debug a suspected native defect, on a
platform without a native build, or during a half-finished upgrade.

To stay on (or return to) the 1.5.x line on Python 3.11+:

```bash
pip install "fhir4ds-v2[duckdb1]"
```

`[duckdb2]` also remains available as the explicit 2.0.x pin. On Python
3.10 it resolves to the 1.5.x line.

After installation, import from the `fhir4ds` namespace:

```python
import fhir4ds

con = fhir4ds.create_connection()
```

## Using in the Browser (WASM)
If you are building a web application, you can use the pre-compiled WASM extensions and Python wheels. See the [WASM Engine](/docs/integrations/wasm-engine/) for details.
