# fhir4ds/realism — working notes

## Where things live

- `corpus.py` — the only loader; leaf module, stdlib only. Everything else
  gets its corpus through `load_corpus`.
- `corrupt.py` — seeded duplicate injection: `CorruptionConfig`,
  `inject_duplicates`, `apply_profile`, the profile registry
  (`PROFILES`, `_PROFILE_FUNCS`), transliteration tables.
- `benchmark.py` — matching/dedup benchmark runner and CLI
  (`python3 -m fhir4ds.realism.benchmark`).
- `piqi_autocoding.py` — separate PIQI auto-coding benchmark and CLI
  (`python3 -m fhir4ds.realism.piqi_autocoding`).
- `__init__.py` — re-export surface only over `corpus` and `corrupt`; the
  `benchmark` module is docstring-only there and must be imported
  explicitly.

## Rules to keep

- Determinism: no wall clock, no unseeded RNG; iterate and sort by
  stringified id; round floats (6 digits) and write reports so runs are
  byte-identical. Keep `report_path` out of the dict until after writing
  (benchmark.py:339-346).
- Keep `__all__` in sync with actual imports in `__init__.py`
  (__init__.py:24-42, 46-65). Note `benchmark.py:43` exports a
  non-existent `QUEUE_FILENAME` — do not import it.
- Corruption profiles return `False` when inapplicable; never return
  `True` without changing the patient — that poisons gold pairs
  (corrupt.py:505-524).
- Keep `PROFILES` and `_PROFILE_FUNCS` in sync (corrupt.py:620-624).
- In `piqi_autocoding.py`, keep the leg order (auto-coding before PIQI
  evals — torch SIGSEGVs otherwise), the 1-thread DuckDB pin (FHIR4-25),
  the isolated child-process leg with native-crash retries, and the
  FHIR4-54 coverage tripwire. The leg mutates the corpus in place; gold
  metrics need the same mutated objects (piqi_autocoding.py:863-865).
- Appended codings are append-only: originals stay first and unchanged;
  appended ones carry `userSelected == False` plus provenance
  (piqi_autocoding.py:501-538).

## Traps

- `realistic_names` and `rebase_dobs` must be on for the MIMIC demo corpus
  or corruption/date matching silently degrade (benchmark.py:286-292).
- Patients without a usable string `id` are silently excluded from
  injection/matching (QA-D6H-001).
- Transliteration must stay DL>1; DL<=1 variants are caught by fuzzy
  matching and weaken the benchmark (corrupt.py:478-484).
- `benchmark.main` exits 0 even on a failed dedup leg; check the report's
  `failed` section, not the exit code.
- `--num-dup-patients -1` means all patients (benchmark.py:430).
- Don't confuse the two `run_benchmark`/`summarize` pairs in
  `benchmark.py` and `piqi_autocoding.py`, or `is_fhir_resource` here with
  the CQL `is_fhir_resource_type`.
- `corpus.py` swallows per-file parse failures once one file parses; a
  `_read_text` error aborts the whole directory load (corpus.py:256-263).

## Tests

Run with: `python3 -m pytest fhir4ds/realism/tests -q`

Architecture page: [docs/architecture/fhir4ds__realism.md](../../docs/architecture/fhir4ds__realism.md)


## v0.0.33 rules

- `rebase_future_birthdates` shifts only a birthDate AFTER today (`date.today()`, or the
  `today=` argument), compared at the date's own precision; a fixed `year > 2000` cutoff
  rebased a cohort born 2001-2015 by a century (QA-D19-001). `today=` is the seam a test
  passes — never a monkeypatched `date`.
