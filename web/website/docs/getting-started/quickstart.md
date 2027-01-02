---
id: quickstart
title: Quick Start
description: "Get running in five minutes: load FHIR resources, translate CQL to SQL, and evaluate quality measures in DuckDB."
---

# Quick Start

## Installation

```bash
# Install the unified FHIR4DS package
pip install fhir4ds-v2
```

## Zero-ETL Connection

The fastest way to get started is to "attach" FHIR4DS to your existing data. Unlike traditional tools, you don't need to load data into a database first.

```python
import fhir4ds
from fhir4ds.sources import FileSystemSource

# Create a connection and mount local NDJSON files (the default format is
# parquet; name ndjson for line-delimited FHIR)
con = fhir4ds.create_connection(
    source=FileSystemSource("data/**/*.ndjson", format="ndjson")
)

# Your data is now available as the 'resources' view
```

## FHIRPath Queries

Run high-performance FHIRPath queries directly against your files:

```python
# Query with native FHIRPath
result = con.execute("""
  SELECT
    fhirpath_text(resource, 'Patient.id') AS patient_id,
    fhirpath_text(resource, 'Patient.name.given[0]') AS given_name
  FROM resources
  WHERE resourceType = 'Patient'
""").fetchdf()
```

## CQL Measure Evaluation

Evaluate clinical logic (like QI-Core quality measures) in a single step:

```python
# Evaluate a Clinical Quality Measure using the high-level API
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

print(result)  # a pandas.DataFrame
```

For production DQM batch runs that start from FHIR `Measure` resources and write
FHIR `MeasureReport` output, use the CLI:

```bash
fhir4ds dqm run --config dqm-run.json
```

See the [Command Line Interface](/docs/user-guide/interfaces/cli/) and
[DQM production recipes](/docs/examples/dqm-recipes/) for end-to-end
batch examples.

## SQL-on-FHIR ViewDefinitions

Flatten complex FHIR structures into standard tabular data:

```python
# Define a ViewDefinition
view_definition = {
    "resource": "Patient",
    "select": [{"column": [
        {"path": "id", "name": "patient_id"},
        {"path": "gender", "name": "gender"},
    ]}]
}

# Generate and execute SQL
sql = fhir4ds.generate_view_sql(view_definition)
patients_flat = con.execute(sql).df()
```

## Where to go next

The [notebooks](/docs/examples/notebooks/) run FHIRPath, CQL, ViewDefinitions, DQM and OMOP mapping in
your browser. To go further, the [Claims-to-Measure Walkthrough](/docs/examples/reference-workflows/) takes
one synthetic cohort from tabular claims to a scored quality measure in five notebooks that need the
installed package and a clone of the repository.
