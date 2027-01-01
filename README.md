# FHIR4DS

**FHIR for Data Science** - A unified suite of high-performance tools for working with FHIR healthcare data in analytical environments.

## Overview

FHIR4DS provides high-performance tools for querying and transforming FHIR data. Built on DuckDB for efficient analytical processing, it offers native support for FHIRPath expressions, CQL clinical quality measures, and SQL-on-FHIR v2 ViewDefinitions.

## Packages (Unified Namespace)

The project is now organized under the `fhir4ds` namespace for a clean, professional API.

| Feature | Import Path | Description |
|-----------|-------------|-------------|
| **FHIRPath** | `fhir4ds.fhirpath` | Core FHIRPath expression evaluator |
| **FHIRPath (DuckDB)** | `fhir4ds.fhirpath.duckdb` | DuckDB UDFs and C++ extension for FHIRPath |
| **CQL** | `fhir4ds.cql` | CQL parser and SQL translator |
| **CQL (DuckDB)** | `fhir4ds.cql.duckdb` | DuckDB UDFs and translations for CQL |
| **ViewDefinition** | `fhir4ds.viewdef` | SQL-on-FHIR v2 ViewDefinition to SQL generator |
| **OMOP Mapping** | `fhir4ds.viewdef.resources.omop` | FHIR R4 → OMOP CDM v5.5 ViewDefinition library (view-join concept resolution, composition runner) |
| **SQLQuery / SQLView** | `fhir4ds.sqlquery` | SQL-on-FHIR v2 Analytics Layer (Library profiles wrapping raw SQL over materialized ViewDefinitions) |
| **DQM** | `fhir4ds.dqm` | Digital Quality Measure orchestrator & audit engine |

### Non-Python Components

- **C++ Extensions**: Located in `extensions/fhirpath` and `extensions/cql`. These provide native high-performance DuckDB extensions.
- **Web Demos**: Located in `web/wasm-demo` and `web/website`.

## Quick Start

### Installation

```bash
pip install fhir4ds-v2

# With optional measure evaluation dependencies (numpy, pandas, etc.)
pip install "fhir4ds-v2[measures]"

# With HAPI PostgreSQL materialization support
pip install "fhir4ds-v2[hapi]"

# With Mongo materialization support
pip install "fhir4ds-v2[mongo]"
```

fhir4ds supports **DuckDB 1.5.6 and 2.0.1** (Python 3.10 resolves 1.5.6,
Python 3.11+ resolves 2.0.1). Any other DuckDB version makes `register()` raise
an error naming the supported versions. To run on the much slower pure-Python
engine instead, set `FHIR4DS_ALLOW_PYTHON_FALLBACK=1`.

### Unified Connection

The easiest way to get started is the `create_connection` helper, which returns a DuckDB connection with all FHIRPath and CQL UDFs pre-registered.

```python
import fhir4ds

con = fhir4ds.create_connection()

# Load FHIR data
con.execute("CREATE TABLE resources AS SELECT * FROM 'data/*.parquet'")
```

### FHIRPath Queries

```python
result = con.execute("""
    SELECT
        fhirpath_text(resource, 'Patient.id') AS patient_id,
        fhirpath_text(resource, 'Patient.name.given[0]') AS given_name
    FROM resources
    WHERE resourceType = 'Patient'
""").fetchdf()
```

### CQL Measure Evaluation

```python
result = fhir4ds.evaluate_measure(
    library_path="./CMS165.cql",
    conn=con,
    output_columns={
        "ip": "Initial Population",
        "denom": "Denominator",
        "numer": "Numerator",
    },
    # Required CQL parameters have no default; supply them or the
    # translation raises TranslationError naming the parameter.
    parameters={"Measurement Period": ("2025-01-01", "2025-12-31")},
)
print(result)
```

### SQL-on-FHIR ViewDefinitions

```python
import json

view_definition = {
    "resource": "Patient",
    "select": [{"column": [
        {"path": "id", "name": "patient_id"},
        {"path": "gender", "name": "gender"},
    ]}]
}

sql = fhir4ds.generate_view_sql(json.dumps(view_definition))
patients_flat = con.execute(sql).df()
```

### Standalone FHIRPath

```python
from fhir4ds.fhirpath import evaluate

patient = {
    "resourceType": "Patient",
    "id": "123",
    "name": [{"given": ["John"], "family": "Doe"}]
}

result = evaluate(patient, "Patient.name.given")
# result: ["John"]
```

## Test Coverage & Compliance

The unified engine is rigorously tested against official specifications.

| Component | Unit Tests | Official Compliance |
|-----------|------------|---------------------|
| `fhir4ds.fhirpath` | ✅ Passing | 1038/1038 FHIRPath R4 (100%) |
| `fhir4ds.cql` | ✅ Passing | 2591/2591 CQL (100%) |
| `fhir4ds.viewdef` | ✅ Passing | 144/144 ViewDefinition v2 (100%) |
| OMOP CDM v5.5 | ✅ Passing | 39/39 OMOP mapping suite (100%) |
| IPS Patient Summary | ✅ Passing | 48/48 IPS conformance suite (100%) |
| `fhir4ds.sqlquery` | ✅ Passing | SQL-on-FHIR Analytics Layer Library profile validation (no official corpus) |
| `fhir4ds.dqm` | ✅ Passing | 47/47 measures, 11,762 cells DQM QI-Core 2025; 74/74 measures, 22,145 cells DQM US-Core 2025 (100%) |

These are the gate results at the cql-tests `cbba01a` corpus pin (2026-12-30):
3,981 of 3,981 across the suites, counting each DQM measure as one entry (its
cell counts are in the table). The CQL row moved from 2226/2226 to 2591/2591:
the official corpus grew to 2,591 cells, every one is scored, and the
upstream-pending ledger that used to hold four cells is empty.

## Browser Apps

Two browser applications run the whole stack client-side, on Pyodide plus
DuckDB-WASM, with no server: the **Viewing Room** and the **CQL Cleanroom**.

The **Viewing Room** browses a FHIR dataset (a resources index above a tree,
with per-type counts) and runs **Views** and **Queries** against it. The
**CQL Cleanroom** is the measure workbench: it loads a CQL measure package,
evaluates it, and holds the same **Views** and **Queries** in one workspace
beside the measure, so one workspace can answer "who is in the gap" (the CQL
evaluation's MeasureReports) and "why" (the patient resources).

Both apps edit a View or Query in one shared pane: the SQL, the JSON, the
dependencies and the results. The Viewing Room gives each View and Query a tab;
the Cleanroom lists the Views and the Queries in one flat list each. Running one
shows its rows in a paged table, the exact SQL that ran, and "How this ran":
Generate, Create, Execute. The Viewing Room browses a gallery of General, US
Core, OMOP and Views-and-Queries samples; the Cleanroom ships four worked
workspaces: CMS69 and CMS125 measure packages, an OMOP CDM v5.5 workspace, and
an *Analytics on FHIR Demo* that puts the CMS125 measure and every OMOP table
over one dataset.

## Architecture

The project follows a **Feature-First** hierarchy:

- `fhir4ds/`: Unified Python package root.
  - `fhirpath/`: Core FHIRPath engine.
    - `duckdb/`: DuckDB-specific FHIRPath integration.
  - `cql/`: Core CQL-to-SQL translator.
    - `duckdb/`: DuckDB-specific CQL integration.
  - `viewdef/`: SQL-on-FHIR v2 ViewDefinition implementation.
  - `sqlquery/`: SQL-on-FHIR v2 Analytics Layer (SQLQuery / SQLView Library profiles).
  - `dqm/`: Digital Quality Measure orchestration.
- `extensions/`: High-performance C++ source for DuckDB extensions.
- `web/`: Documentation website and interactive WASM demos.

## Development

### Setup

```bash
# Clone the repository
git clone https://github.com/fhir4ds/fhir4ds.git
cd fhir4ds

# Install in editable mode with development dependencies
pip install -e ".[dev]"
```

### Running Tests

Pytest is configured in `pyproject.toml`. The config disables the auto-loaded
`pytest-benchmark` plugin because it can hang pytest startup/collection in this
workspace; normal benchmark runs use the scripts in `benchmarks/` instead.

```bash
# Run all Python tests
pytest fhir4ds/

# Run specific subpackage tests
pytest fhir4ds/fhirpath/tests/unit/
pytest fhir4ds/dqm/tests/

# Run official spec conformance suites
python3 conformance/scripts/run_all.py
```

### WASM Demo Release Process

The interactive CQL playground at `web/wasm-demo/` embeds a Python wheel served to Pyodide. After any Python source change or version bump, update the WASM demo:

```bash
# 1. Build the Python wheel
hatch build -t wheel

# 2. Copy to public/ and remove the old version
cp dist/fhir4ds_v2-NEW_VERSION-py3-none-any.whl web/wasm-demo/public/
rm web/wasm-demo/public/fhir4ds_v2-OLD_VERSION-py3-none-any.whl

# 3. Build the WASM demo
cd web/wasm-demo && npm run build

# 4. ⚠️ Deploy to website static directory (required — website uses a pre-built snapshot)
cd ..  # back to repo root
rm -rf web/website/static/wasm-app
cp -r web/wasm-demo/dist/. web/website/static/wasm-app/

# 5. Verify — all 13 tests must pass
cd web/wasm-demo && npx playwright test tests/e2e/playground.spec.ts tests/e2e/web-component.spec.ts
```

> **Why step 4 matters:** The website's `static/wasm-app/` is a pre-built snapshot served
> by Docusaurus. It is NOT auto-updated when `web/wasm-demo/` is rebuilt. Skipping step 4
> causes the standalone demo to work while the website CQL playground fails with a Pyodide error.
>
> **Why `duckdb` is excluded from Pyodide:** `duckdb` has no pure Python wheel on PyPI.
> The Pyodide worker uses `deps=False` and manually installs only the required pure-Python
> dependencies. Do not add native C extension packages as hard imports in `fhir4ds.cql`
> or any module imported by the WASM worker. See `AGENTS.md` and `web/wasm-demo/AGENTS.md`
> for full details.

## Benchmarks

Performance benchmarking tools and results are located in the `benchmarks/` directory. See [benchmarks/AGENTS.md](./benchmarks/AGENTS.md) for details.

## License

This project is dual-licensed:

1.  **Open Source:** GNU Affero General Public License v3 (AGPL-3.0). See [LICENSE](LICENSE) for details.
2.  **Commercial:** A proprietary license for enterprise use, embedding in closed-source products, and high-performance C++ extensions.

For commercial licensing inquiries, please contact **contact@fhir4ds.com**.
