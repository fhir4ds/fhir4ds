# FHIR4-167 - the evaluation request: evidence

Card: FHIR4-167 (release blocker). Since PR #117 the evaluation timezone was read
three unrelated ways (Python: the host's local offset; translator: the DuckDB
session `TimeZone` behind `CURRENT_TIMESTAMP`; C++: the host clock), so DQM
answers depended on the host's `TZ` (qi-core 47/47 in UTC, 44/47 in
America/Chicago; CMS143 patient `999429c0`).

## The rules applied (CQL 1.5.3, 2019 May STU4, Appendix B - CQL Reference)

Source: <https://cql.hl7.org/2019May/09-b-cqlreference.html> ("Clinical Quality
Language Release 1, 2019 May Ballot (STU4)"), fetched 2026-12-22.

| # | Section | Text (verbatim) | What it decides here |
|---|---|---|---|
| 1 | 3.19 ToDateTime | "As with Date and Time literals, DateTime values may be specified to any precision. If no timezone offset is supplied, the timezone offset of the evaluation request timestamp is assumed." | an offset-less DateTime takes the REQUEST offset (never the host's) |
| 2 | 3.10 ConvertsToDateTime | same sentence | conversion checks agree with ToDateTime |
| 3 | 8.5 DateTime | "If timezoneOffset is not specified, it is defaulted to the timezone offset of the evaluation request." | the constructor's default offset is the request's |
| 4 | 8.9 Now | "The Now operator returns the date and time of the start timestamp associated with the evaluation request." ... "The operation will always return the same value within any given evaluation, ensuring that the result of an expression containing Now will always return the same result." ... "The operation will return the timestamp associated with the evaluation request, allowing the evaluation to be performed with the same timezone offset information as the data delivered with the evaluation request." | Now() is one value per evaluation, at the request offset |
| 5 | 8.18 Today | "The Today operator returns the date of the start timestamp associated with the evaluation request." | Today() is the calendar date of that instant AT THE REQUEST OFFSET |
| 6 | 8.17 TimeOfDay | "The TimeOfDay operator returns the time of day of the start timestamp associated with the evaluation request." | likewise |
| 7 | 8.2 After, 8.3 Before, 8.12 Same As, 8.13 Same Or After, 8.14 Same Or Before; 9.24 Same As, 9.25 Same Or After, 9.26 Same Or Before (intervals) | "As with all date and time calculations, comparisons are performed respecting the timezone offset." | explicit offsets are honoured in comparisons |

Rule 1 + rule 7 are what makes the CMS143 shape flip BY SPEC under another
request offset: `Interval[@2026-01-01T00:00:00.000, @2026-12-31T23:59:59.999]`
(no offsets written) `includes` a period ending `2027-01-01T00:00:00.000+00:00`.
Under a UTC request the period ends after the measurement period (the fixture's
answer, `false`); under `-06:00` the measurement period's bounds ARE `-06:00`,
so it runs to `2027-01-01T05:59:59.999Z` and the answer is `true`. That is
correct behaviour for a *configured* offset and a defect only when the offset
silently follows the host.

## Evaluation policy (Joel's decision, 2026-12-22)

- The default fhir4ds evaluation is **UTC**. A caller-supplied evaluation
  timestamp with an offset is honoured.
- The request is captured **once** per evaluation and shared by the translator,
  the Python engine, and (stage 2) the native C++ and WASM engines.
- **Nothing reads the host clock for the offset** during an evaluation.
- Official conformance testing uses a live clock in UTC (the fixture
  expectations were captured that way); repeatability testing fixes the
  timestamp.

## What stage 1 (this run: Python fallback + translator) implements

- `fhir4ds/cql/duckdb/evaluation.py`: immutable `EvaluationRequest`
  (`offset_minutes`, optional fixed aware `timestamp`);
  `current_evaluation_request()` defaults to `EvaluationRequest()` = UTC, live clock.
- Zone-independent Now/Today/TimeOfDay SQL (`fhir4ds/cql/translator/evaluation_sql.py`):

      CAST(epoch_ms(epoch_ms(CURRENT_TIMESTAMP) + <offset_minutes> * 60000) AS TIMESTAMP)

  rendered with `strftime` (no zone), `.` + `printf('%03d', ... % 1000)` and the
  written suffix. `CURRENT_TIMESTAMP` is a TIMESTAMPTZ (an instant), the shift is
  integer arithmetic and `strftime` reads a plain TIMESTAMP, so the session
  `TimeZone` takes no part. Verified on DuckDB **1.5.6** and **2.0.1** under
  `UTC`, `America/Chicago`, `Asia/Tokyo` and `Australia/Lord_Howe` with offsets
  0, +05:30, +09:45, -06:00, -14:00 (cross-checked against Python's `datetime`).
  A fixed timestamp renders as literals.
- Public surface: `fhir4ds.set_evaluation_request(connection, timestamp=None,
  *, offset_minutes=None)`; `evaluation_timestamp` / `evaluation_offset_minutes`
  on `CQLToSQLTranslator`, `translate_cql`, `translate_library`,
  `translate_library_to_sql` and both `evaluate_measure` functions.
- The DQM conformance harness sets the request explicitly to UTC (live clock).

## Stage 2 (C++ / WASM) still to do

- `cql_set_evaluation_offset(<minutes>)` in both extensions; `evaluation_request_offset_minutes()`
  (`extensions/cql/src/cql/boundary.cpp`, the `localtime_r` site) reads that value.
- `DateTimeNowFunc` / `GetToday` / `DateTimeTimeOfDayFunc` / `AgeNowText`
  (`system_clock::now`, local) render from the request (fixed timestamp honoured).
- `cql_timezone_offset` (`boundary.cpp:968`) through the same request.
- Rebuild every native slot and WASM; re-capture the browser catalog; Step 0 green.

## Stage 2b (browser surface and one rule for a supplied request)

- WASM bundles rebuilt from the stage-2a sources
  (`scripts/build_wasm_extensions.py --build --extension <cql|fhirpath>`); the
  browser catalog, re-captured, lists `cql_set_evaluation_offset` and
  `cql_set_evaluation_timestamp` (Step 0 green with `FHIR4DS_REQUIRE_WASM_PARITY=1`).
- The desktop macros (the single source of the generated browser bundle) no longer
  embed a rendered request: `Now()` is `dateTimeNow()`, `Today()`
  `CAST(dateTimeToday() AS DATE)`, `TimeOfDay()` `dateTimeTimeOfDay()`, and
  `ToString` appends `substr(dateTimeNow(), -6)`. They therefore answer from the
  engine's request exactly as the native `DateTimeNowFunc` does, on desktop and in
  a browser without Python. Measured on real duckdb-wasm (Tier B,
  `test_b8_evaluation_request_reaches_the_now_family_on_the_real_engine`):
  after `cql_set_evaluation_timestamp(1893558840000)` and
  `cql_set_evaluation_offset(330)`, `Now()` is `2030-01-02T10:04:00.000+05:30`,
  `Today()` `2030-01-02` (DATE), `TimeOfDay()` `T10:04:00`, and
  `ToString('2024-01-01T10:00')` `2024-01-01T10:00+05:30`; the default is `+00:00`.
  `ENGINE_MACRO_DIFFS` pins `today` for the 1.5.6 -> 2.0.1 pair (the engines print
  the cast target as `"DATE"` and `DATE`).
- ONE RULE for a caller-supplied request: `evaluate_measure(..., evaluation_timestamp=...)`
  has a connection, so it applies the request to the engines through
  `fhir4ds.set_evaluation_request`. The pure translation entry points
  (`CQLToSQLTranslator`, `translate_cql`, `translate_library`,
  `translate_library_to_sql`, `translate_library_to_population_sql`) configure the
  translator only; their docstrings say `set_evaluation_request(connection, ...)` is
  required before executing the SQL. Pinned by
  `fhir4ds/cql/duckdb/tests/integration/test_fhir4_167_engine_agreement.py`
  (translator literal == native UDF == Python UDF == SQL macros).
- Observed, not changed: on a LIVE clock the native `dateTimeNow` reads the clock
  per expression, so two calls in one SELECT can differ by a millisecond (the
  translator's own SQL has the same property). A fixed timestamp is exact. Marking
  the function consistent-within-query is a C++ change for a later step.
- NOTE for the web apps: nothing in the apps calls `cql_set_evaluation_*` yet, so a
  browser evaluation runs on the default (UTC, live clock) until an app sets it.

