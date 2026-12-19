# Rules — Serve layer

Rules a maintainer must keep, moved VERBATIM from `fhir4ds/serve/AGENTS.md`. Each entry keeps its id
(`SV###`) so older notes that cite a section still resolve.
Not auto-loaded into any agent's context; the package `AGENTS.md` links here.

| id | title | package |
|---|---|---|
| SV001 | Serve Layer Agent Notes (`fhir4ds/serve/`) | fhir4ds/serve/AGENTS.md |
| SV007 | Validation | fhir4ds/serve/AGENTS.md |

<a id="SV001"></a>

# Serve Layer Agent Notes (`fhir4ds/serve/`)

FHIR R4 HTTP surface that projects the engine as a FHIR API: the SQL-on-FHIR v2
operations `$sqlquery-run` and `$viewdefinition-run`/`$run`, the Library and
ViewDefinition registries that back them, a derived CapabilityStatement, the CQL
`$cql` conformance facade and container image (phase 2), and (phase 3) a
FHIR-native **write** surface over a versioned append-only log that publishes to
the `fhir4ds/bulk-publish-demo-data` dataset.

Design doc: `docs/design/serve-layer.md`. Container assets:
`deploy/docker/fhir4ds-serve/`.


<a id="SV007"></a>

## Validation

```bash
python3 -m pytest fhir4ds/serve/tests -q          # 324 tests, ~2.6min (1 skipped)
python3 -m pytest fhir4ds/cql/tests/unit -q       # the facade's own suite, unchanged
python3 -m ruff check fhir4ds/serve fhir4ds/operations/capabilities/ fhir4ds/cli/
python3 fhir4ds/serve/tests/container_smoke.py    # docker build + run + 24 probes
FHIR4DS_HF_INTEGRATION=1 HF_TOKEN=... \
  python3 -m pytest fhir4ds/serve/tests/test_store_hf.py -q   # live Hub publish
```

The container smoke needs a Docker daemon and a few minutes; it is a script, not
a pytest module, so unit runs never depend on Docker.

`fhir4ds/operations/capabilities/measure.py` and `translate.py` carry
pre-existing Ruff findings unrelated to this package; scope lint checks to the
files you touch.


