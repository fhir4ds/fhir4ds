# CLI Contributor Notes

The `fhir4ds.cli` package owns the installed `fhir4ds` command declared in
`pyproject.toml`.

## Structure

- `main.py` defines the top-level `fhir4ds` parser and dispatches subcommands.
- `dqm.py` defines the `fhir4ds dqm` command group.
- `workload.py` defines `fhir4ds workload extract|assess|baseline|replay|candidates` (ADR 0017
  for `candidates` and `replay --candidates`; plan
  FEATURE_WORKLOAD_AWARE_QUALITY_REPORTING §5.1); `python -m fhir4ds.workload`
  is the same command (`fhir4ds/workload/__main__.py`).
- `profile.py` defines `fhir4ds profile run|compare|report` (AMUX-312): a profile of a
  suite fixture (`--suite --measure`) or a snapshot (`--snapshot`, attached
  read-only like `workload assess`); a failed statement is written with its
  failure and exits `1` (rules in `fhir4ds/profile/AGENTS.md`). `compare BEFORE
  AFTER --out DIR` writes `compare.json` and `compare.md`: exit `2` (nothing
  written) when an identity field differs or a file is not a profile, `1` when
  the results are not equivalent (written, no cost table), `0` otherwise.
  A differing input (`identity.input_identity`: source relation content, terminology, patient
  scope, a library text by alias, suite fixture; PR124-R01) is also `2`, one line per field,
  whatever the results; an input not taken on either side is a warning and the summary line
  says `inputs unverified` (exit `0`).
  `run --translate-only` implies `--repeats 0`; another `--repeats` with it is `2`.
  Every output (`--output`, the report's `profile.md`/`index.html`, `compare.json`/
  `compare.md`) is refused with `2` before anything is written when it is also a
  file the command reads - snapshot, main CQL, every `*.cql` under `--include-dir`,
  every file under a `--valuesets` directory, and for `--suite` the fixture CQL,
  includes, value sets and test directory - or another output (PR124-R04;
  `_protected_inputs` + `_refuse_aliasing`, the workload CLI's inode/device check).
  A new input path goes into `_protected_inputs` in the same change.
- `profile run --snapshot` refuses a `--population` label given twice (exit 2, nothing
  written): one output column maps to one definition, as workload replay requires
  (PR124-R02); the workload CLI's own `--population` keeps every definition.
- `compare` prints `not comparable: ...` (naming the profile, the failed stage or the
  mode) and exits `1` with no cost table when either profile has a capture `error`, an
  incomplete execute stage, an unstable result, or a `plan-only` / `translate-only` mode
  (PR124-R03); `run` exits `1` on a capture error and the artifact still says
  `incomplete: N of M samples`.
- `tests/` contains CLI-focused tests. Add tests here when changing parser
  behavior, exit codes, config translation, or user-visible output.

## Design Rules

- Command modules import their heavy packages INSIDE the command functions
  (`workload.py::_run_extract` imports `fhir4ds.workload` and the CQL parser
  there), so `fhir4ds <other command>` and `import fhir4ds` never pay for them;
  `cli/main.py` imports the command module lazily too (`workload`, `bcda`).
- `fhir4ds workload assess` attaches the snapshot read-only and reads it through
  a view (the reporting CLI's `--rubric` path does the same); it never writes to
  the caller's database. Its ValueSet table is read by the fully qualified name
  `workload_snapshot.main.valueset_codes` through `replay.load_terminology`
  (snapshot first, `--valuesets` files on top); a missing source table is a
  typed `ValueError` (exit 2), a missing snapshot ValueSet table is not an error. Exit `1` when the assessment has unavailable inputs
  (the file is still written), `2` for bad input; parse errors reach the user.
- `--include-dir` resolves an include by the version the `include` declares:
  `<dir>/<Name>-<version>.cql`, then `<dir>/<version>/<Name>.cql`, and only
  then `<dir>/<Name>.cql` (CR-004: the unversioned file may be another
  version's text). A fallback is a stderr warning naming the alias, the
  declared version and the file loaded, printed AFTER the extraction (the
  loader learns it while walking); the contract's `declared_version` still
  records the mismatch. A missing include is a warning and a coverage gap,
  never a silent success.
- `assess` requires `--db`: the assessment is bound to the snapshot file's
  sha256, so there is no in-memory default (CR-006).
- `extract --listing FILE [--listing-format markdown|html]` renders the contract
  for a measure author; `assess --baseline FILE` carries a baseline run into the
  assessment. `baseline` writes per-patient population flags; `replay` writes
  `{finding_id: {state, before, after[, error]}}` for the reporting
  `--measure-impacts` and exits `1` when a finding is `undetermined` (the file is
  still written). Both take `--db FILE` (read-only), `--population LABEL=DEF`
  (repeatable; a label keeps every definition given for it), `--measure FILE`
  (populations, stratifiers and supplemental data of a Measure resource),
  `--parameter NAME=START..END`, `--valuesets`; `replay` also `--findings
  findings.json --edits EDITS.json --workload-id ID`. Their loaders return a
  parsed library (`_parsed_library_loader`).
- `candidates --contract --db --output [--source-table] [--valuesets ...] [--baseline]`
  writes `CANDIDATES.json` (schema 1: `observed`, `candidates`, never `confirmed`) on
  the `assess` bindings. `replay` needs at least one of `--edits` (with
  `--findings`) and `--candidates`; the candidates' envelope is verified against the
  replay's own (exit 2, the field named); the output is `IMPACTS.json` schema 2
  and the summary line prints the three counts separately. A candidates file built
  without `--baseline` predicts no label, so no candidate can be `confirmed`:
  `replay --candidates` prints a WARNING naming how many (tested).
- `baseline` / `replay` exit `2` when the CQL references a value set that is
  neither in the snapshot nor in `--valuesets` (membership would be unknown,
  so the baseline would not be ground truth); `--allow-unloaded-valuesets`
  accepts it. `replay` exits `2` when no finding names `--workload-id`.
- `--population` is never collapsed: `dict(...)` over the pairs used to keep
  only the last definition of a shared label (supplemental data). Replay
  itself needs one Boolean definition per label and says so otherwise.
- No output aliases an input: `_check_paths` runs `validate_output_paths` (resolved
  paths, plus `os.path.samefile` for hard links) against every input and against the
  other outputs BEFORE any evaluation; a hit is `OutputPathError` (exit 2) and nothing
  is written. JSON goes through `write_json_atomic` (temp file in the target directory,
  then `os.replace`). `--listing` is an output, not an input.
- Keep the top-level command thin. Feature-specific parsing should live in the
  feature module, not in `main.py`.
- CLI arguments should translate into the same dataclasses used by the Python
  API. For DQM, this means `DQMRunConfig`, `MeasureSpec`, `SourceSpec`,
  `OutputSpec`, `AuditSpec`, and related config objects.
- Prefer config-file workflows for production behavior and flags for quick
  single-measure runs.
- Return stable process exit codes:
  - `0` for success.
  - `1` for a completed command with failed measure records, an engine error, or
    a refused write (also on an existing output file).
  - `2` for invalid command-line/config input, including a CQL text that does
    not parse or translate.
  - One classifier decides which: `fhir4ds/cli/exit_codes.py::exit_code_for` (a
    path that cannot be what the command names, an existing file the process may
    not read, or a value that does not parse, is `2`; a refused write, a database
    I/O error or any other failure of the run is `1`). Every CLI calls it instead
    of writing its own. The JSON-envelope adapters (`cql`, `verify`, `fhirpath`)
    catch instead of raising: they still print `{ok: false, diagnostics}` and take
    their code from `exit_codes.exit_code_for_envelope` (an input diagnostic is
    `2`, anything else `1`); never `return 1` for them by hand. A
    `PermissionError` on an output is a refused write (`inputs.output_problem`
    raises `RefusedWriteError`, exit `1`) whether or not the file exists.
- Every path, JSON argument and dataset is read through `fhir4ds/cli/inputs.py` before a
  command evaluates (QA-D08-002): a problem is an `InvalidInputError` that names the argument
  and file. `exit_code_for` is phase-aware: wrap the evaluating section in
  `exit_codes.run_phase()` so an engine or code error there is `1`, never `2` (QA-D08-003);
  `cli/main.py` is the last boundary (a bug keeps its traceback). Never add a per-command
  `except` with its own tuple: `report(program, exc)`. A `--data` directory contributes
  its NDJSON files and reads its `.json` files only when it holds no NDJSON;
  a `.json` dataset member is classified (Bundle or resource) from the first
  64 KiB (`inputs._document_kind`), never by parsing a whole Bundle.
 No `--timeout-seconds`-style option
  that is parsed and not enforced (QA-D20-010).
- Print machine-readable details only where the command promises them. `dqm
  inspect` prints JSON; `dqm run` prints concise human status lines.
- Keep secrets out of rendered command output. Do not echo connection strings,
  credentials, or cloud secret values.

## Validation

Run focused CLI tests after changing this package:

```bash
python3 -m pytest fhir4ds/cli/tests -q
```

For DQM changes that affect batch execution or outputs, also run:

```bash
python3 -m pytest fhir4ds/dqm fhir4ds/cli/tests -q
python3 conformance/scripts/run_dqm.py
```

The repository currently has pre-existing Ruff findings outside this package, so
prefer focused lint checks for files you touched.

- `profile run` / `profile compare` (AMUX-312): rules live in `fhir4ds/profile/AGENTS.md`.
  A profile's `function_backends.backend` names what the bundles PROVIDE; what runs on the
  captured engine is each row's `execution` (PR124-R06): DuckDB built-ins stay DuckDB on
  `--engine fallback`, only fhir4ds-provided functions run the Python implementation.
