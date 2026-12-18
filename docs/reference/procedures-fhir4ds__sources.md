# Rules — Sources

Rules a maintainer must keep, moved VERBATIM from `fhir4ds/sources/AGENTS.md`. Each entry keeps its id
(`SR###`) so older notes that cite a section still resolve.
Not auto-loaded into any agent's context; the package `AGENTS.md` links here.

| id | title | package |
|---|---|---|
| SR001 | fhir4ds.sources — Zero-ETL Source Adapters | fhir4ds/sources/AGENTS.md |
| SR007 | Adding a New Adapter | fhir4ds/sources/AGENTS.md |

<a id="SR001"></a>

# fhir4ds.sources — Zero-ETL Source Adapters


<a id="SR007"></a>

## Adding a New Adapter

1. Create `fhir4ds/sources/<name>.py`
2. Implement a class with `register(con)` and `unregister(con)` methods
3. Call `validate_schema(con, self.__class__.__name__)` at the end of `register()`
4. Optionally implement `supports_incremental()` and `get_changed_patients()` for delta tracking
5. Register in `fhir4ds/sources/__init__.py` and add to `__all__`
6. Write unit tests covering: happy path, schema validation error, idempotency, unregister safety


