# fhir4ds.realism — architecture
Part of: [fhir4ds](../../AGENTS.md).

## Purpose

The realism package is a realism validation harness for patient matching and
resource dedup (AMUX-150 follow-on). It builds gold-labeled benchmarks:
load a FHIR corpus deterministically, inject corrupted duplicate patients,
run the matching and dedup stacks, and score precision/recall against gold
pairs. It also hosts the PIQI auto-coding benchmark, which strips codings
from a corpus, re-codes it with the AutoCoder, and scores recovery against
the stripped gold codings.

## Module map

### `fhir4ds/realism/`

| file | responsibility | key symbols |
|---|---|---|
| `__init__.py` | Pure re-export surface over `corpus` and `corrupt`; the `benchmark` module is described in the docstring but not imported here | `load_corpus`, `inject_duplicates`, `CorruptionConfig`, `GoldPair`, `InjectionResult`, `apply_profile`, `TRANSLITERATION_GROUPS`, `__version__` |
| `corpus.py` | Leaf loader: reads NDJSON directories, Bundle JSON/JSONL files, or single files into a deterministically sorted `list[dict]` | `load_corpus`, `load_ndjson_dir`, `load_bundle_file`, `bundle_entries`, `iter_ndjson_resources`, `is_fhir_resource` |
| `corrupt.py` | Duplicate-injection harness: corruption profiles, transliteration tables, seeded config/result dataclasses, corpus-repair helpers, and the injection entry point | `PROFILES`, `DEFAULT_PROFILE_WEIGHTS`, `CorruptionConfig`, `GoldPair`, `InjectionResult`, `inject_duplicates`, `apply_profile`, `realisticize_names`, `rebase_future_birthdates`, `damerau_le1_typo` |
| `benchmark.py` | Matching/dedup benchmark runner and CLI (`python3 -m fhir4ds.realism.benchmark`): inject, run the full matching stack, score P/R vs gold pairs, run dedup, optional PIQI leg, write a deterministic JSON report | `run_benchmark`, `summarize`, `main`, `_inject`, `_matching_section`, `_dedup_section`, `_piqi_section`, `REPORT_FILENAME` |
| `piqi_autocoding.py` | PIQI auto-coding benchmark CLI (`python3 -m fhir4ds.realism.piqi_autocoding`): build a deterministic patient slice, strip codings, run the AutoCoder, score gold recovery and PIQI scorecards, write a deterministic JSON report | `run_benchmark`, `run_autocoder`, `evaluate_slice`, `assert_autocoding_coded_something`, `AutocodingCoverageError`, `build_slice`, `strip_codings`, `census_text_only`, `gold_accuracy`, `summarize`, `main` |
| `fetch_mimic_demo.sh` | Shell script; not covered by the notes reviewed for this page | — |
| `tests/` | Test suite for the package | — |

`corpus.py` is a leaf with no repo dependencies. `corrupt.py` builds the
duplication layer on top of it conceptually (both are in-memory; corrupt
does no I/O) and depends on fhir4ds.matching.normalizers for nickname and
text normalization, including a deferred import of the private
`_NICKNAME_GROUPS`. `benchmark.py` consumes the loaders and injection layer
to drive the matching stack (fhir4ds.matching) and the dedup pipeline
(fhir4ds.dedup) in in-memory DuckDB databases, optionally invoking the
PIQI rubric package. `piqi_autocoding.py` is a parallel benchmark runner
sharing `corpus.py` and the PIQI tooling, but it defines its own
`run_benchmark`/`summarize` pair, unrelated to `benchmark.py`'s.

## How it fits together

1. A corpus is loaded with `corpus.load_corpus`, which dispatches on path
   shape: directory to `load_ndjson_dir`, file to `load_bundle_file`;
   output is always sorted by `(str(resourceType), str(id))`
   (corpus.py:267-273).
2. `corrupt.CorruptionConfig` (validated in `__post_init__`) parameterizes
   an injection run: seed, patient/duplicate counts, profile weights,
   `realistic_names`, `rebase_future_birthdates` (corrupt.py:257-278).
3. `corrupt.inject_duplicates` sorts inputs by id, optionally realisticizes
   synthetic names and rebases future birthdates, deep-copies
   `dups_per_patient` duplicates per selected patient, applies profiles via
   `apply_profile` (one weighted pick, then optional stacking), rewrites
   clinical `subject`/`patient` references, and returns an
   `InjectionResult` with `gold_pairs` and `honest_negative_ids`
   (corrupt.py:725-776).
4. `benchmark.run_benchmark` orchestrates: `_inject` loads and filters the
   corpus and calls `inject_duplicates`; `_matching_section` indexes all
   patients into in-memory DuckDB matching tables, runs the corpus pass,
   and computes precision/recall plus per-profile recall vs gold pairs;
   `_dedup_section` runs `run_dedup` plus a pure `dedup_pass` cluster
   sanity check; `_piqi_section` optionally evaluates the packaged PIQI
   "sample" rubric (benchmark.py:176-262).
5. `benchmark.main` (CLI) writes the report to
   `output_dir`/`REPORT_FILENAME` and prints `summarize`
   (benchmark.py:339-346, 444).
6. Separately, `piqi_autocoding.run_benchmark` builds a patient slice with
   `build_slice`, censuses text-only CodeableConcepts, strips codings with
   `strip_codings` (vital-sign Observations are the unstripped control
   class), runs the AutoCoder via `run_autocoder` (isolated in a child
   process by default), and scores `gold_accuracy`, PIQI scorecards
   (`evaluate_slice`, `per_class_index`), and the recovery table, writing
   `piqi_autocoding_report.json`.

## Dependencies

In (repo): fhir4ds.matching (corpus pass, store/tables, normalizers),
fhir4ds.dedup (`run_dedup`, `dedup_pass`), fhir4ds.fhirpath.duckdb
(`register_fhirpath`), fhir4ds.piqi (`evaluate_rubric`, `load_piqi_views`,
authoring `build_rubric`, `VIEWS`), fhir4ds.cql.loader (`AutoCoder`,
`AutoCoderConfig`, autocoding extension URLs, category resolution),
fhir4ds.cql.terminology.system_mappings. External: `duckdb`, plus the
standard library.

Out: the package root re-exports `TRANSLITERATION_GROUPS` and
`damerau_le1_typo` for `scripts/train_name_embedding.py` (and its calibrate
and bench siblings); `scripts/bench_name_embedding.py` uses
`CorruptionConfig` and `inject_duplicates`. No other non-test consumers
were found.

## Resources

- Reads FHIR corpora from disk (NDJSON, JSON, JSONL, optional gzip) via
  `corpus.load_corpus`.
- `benchmark.run_benchmark` writes `realism_report.json` into the output
  directory and may write a dedup curation-queue JSONL; it also reads a
  curation queue file when `run.curation_queue_path` is set.
- `piqi_autocoding.run_benchmark` writes `piqi_autocoding_report.json`
  (JSON with indent 2, sorted keys, trailing newline).
- The PIQI leg loads packaged PIQI views and may connect to DuckDB with
  `allow_unsigned_extensions: True` (benchmark.py:241-262).

## Invariants and traps

- Determinism is a contract in every runner: no wall clock, no unseeded
  RNG, floats rounded, outputs sorted by stringified id; same corpus +
  config gives byte-identical reports (corrupt.py:30-33; benchmark.py:339-346;
  piqi_autocoding.py:48-51).
- `benchmark.__all__` exports `QUEUE_FILENAME`, but no such symbol is
  defined in the file — importing it raises AttributeError
  (benchmark.py:43).
- `benchmark.main` exits 0 even when the dedup leg failed; dedup failures
  are recorded as a `failed: True` section, not raised
  (benchmark.py:176-187, 194-205).
- `--num-dup-patients -1` means "every patient" and is mapped to `None`
  (benchmark.py:430).
- `realistic_names` and `rebase_dobs` must be enabled on the MIMIC demo
  corpus or name corruption / date matching silently degrade
  (benchmark.py:286-292).
- Patients without a usable string `id` are excluded from injection and
  matching (kept only in some clinical-resource sets) — QA-D6H-001
  (corrupt.py:112-123, 721-723; benchmark.py:72-79; piqi_autocoding.py:217-224).
- Returning `False` from a corruption profile means "inapplicable,
  unchanged"; returning `True` without changing the patient would poison
  the gold pair. `clean_copy` is special-cased to return `True` while
  changing nothing (corrupt.py:505-524, 614-619).
- The transliteration profile deliberately picks variants at
  Damerau-Levenshtein distance > 1; a distance-1 variant silently weakens
  the benchmark because DL<=1 fuzzy matching already catches it
  (corrupt.py:478-484).
- `apply_profile`'s error message lists `sorted(PROFILES)` while dispatch
  reads `_PROFILE_FUNCS`; the two must stay in sync (corrupt.py:620-624).
- In `corpus.py`, a directory where at least one file parses silently
  absorbs other files' parse failures, and only `ValueError`s from NDJSON
  iteration are caught per file — a `_read_text` error aborts the whole
  load (corpus.py:256-263).
- `bundle_entries` silently skips entries without a valid resource;
  link/request-only entries vanish without notice (corpus.py:149-153).
- The auto-coding leg mutates the corpus in place; `gold_accuracy` relies
  on the augmented list being the same mutated objects (joined by
  (type, id)) — passing copies breaks gold metrics silently
  (piqi_autocoding.py:667-668, 863-865).
- Strip-mode leg order is deliberate: auto-coding runs before the heavy
  PIQI evaluations because torch SIGSEGVs when started after several full
  PIQI legs in one process (piqi_autocoding.py:1155-1162).
- DuckDB is pinned to 1 thread (FHIR4-25): one thread per connection, and
  a multi-threaded executor next to the ML runtime crashes on some hosts
  (piqi_autocoding.py:39-46, 95-107, 546-549, 1025-1052).
- The isolated auto-coding leg retries only native crashes/hangs (up to
  `AUTOCODING_ATTEMPTS`); Python exceptions are re-raised without retry
  (piqi_autocoding.py:1380-1382).
- The FHIR4-54 tripwire (`AutocodingCoverageError`, CLI exit code 2) fires
  only when codable resources exist; `count_codable_resources` must mirror
  the leg's actual config (REV-013) or it silently no-ops
  (piqi_autocoding.py:802-830, 1140-1146, 1527-1532).
- Appended codings are append-only: originals stay byte-identical at the
  front of `coding[]`, appended ones carry `userSelected == False` and
  provenance (piqi_autocoding.py:501-538).
- Naming collisions: realism.benchmark.run_benchmark and
  realism.piqi_autocoding.run_benchmark are different symbols; likewise
  `is_fhir_resource` here is unrelated to the CQL
  `is_fhir_resource_type`, and `corrupt._rewrite_patient_ref` (singular)
  is distinct from an unrelated `_rewrite_patient_refs` elsewhere.
- `rebase_future_birthdates` shifts only a birthDate AFTER today (`date.today()`, or the `today=` argument), compared at the date's own precision; `today=` is the seam a test passes (`fhir4ds/realism/corrupt.py`).

## Open questions

- How the package-local `__version__` "0.0.31" relates to the top-level
  fhir4ds package version, and whether any external consumer relies on the
  package-root re-exports rather than importing from `corpus`/`corrupt`
  directly (raised by the `__init__.py` notes).
- `GoldPair` is imported in `benchmark.py` but only used via
  `injection.gold_pairs`; whether it has another role there is not visible
  (`benchmark.py` notes). `QUEUE_FILENAME` was presumably meant to name the
  curation queue file, but where the actual filename is decided lives in
  the dedup package.
- How `realisticize_names` is enabled in production benchmark runs
  (presumably via `CorruptionConfig.realistic_names` in corrupt.py after
  line 500) was not established from the notes; likewise no non-test
  caller of `benchmark.summarize`/`piqi_autocoding.summarize` outside the
  CLIs was found, so how the benchmarks are invoked in CI/pipelines is
  unclear (corrupt.py and piqi_autocoding.py notes).
- Details of the QA tickets referenced in docstrings (QA-D6E-001/002/003/
  004, QA-D6S-001, QA-D6H-001, AMUX-150, FHIR4-25, FHIR4-54, REV-013) are
  outside the reviewed notes.
- `fetch_mimic_demo.sh` exists in the package but was not documented by the
  notes reviewed for this page.

