# S123 — The testpaths sweep is sharded from the collected set, never from a list (WP-70)

**Rule.** The full sweep runs on every PR and every push to `dev` as ten parallel jobs,
`Sweep shard 0..9 of 10`, plus one summary, `Sweep summary (every test once)`. The summary is
the status to require for branch protection. No job passes a hand-maintained path list.

## How it works

- Each shard job runs `python scripts/shard_testpaths.py plan --count 10 --index i --out files.txt`.
  The script collects the whole tree with no path argument (the configured `testpaths`, about 21 s
  for 19.5k tests) and deals the collected FILES by measured duration: longest first, to the shard
  with the least load so far. The shard then collects its own files and runs `pytest -n auto` on
  them.
- `.github/test-durations.json` is the duration table: one full local run recorded by
  `scripts/shard_durations_plugin.py`. It decides balance only. A test with no recorded duration
  (a new test, a renamed file) is charged the 90th percentile of recorded per-test durations, so
  it is never treated as free and never left out: whatever is collected is dealt.
- Each shard uploads the ids it collected as `shard-ids-<i>.txt` (one name per shard).
- The summary job runs with `if: always()`. It fails if any shard is not `success`; otherwise it
  collects the tree again, independently, and runs
  `python scripts/shard_testpaths.py check --whole whole-ids.txt --shard shard-ids-*.txt`, which
  fails if any id is missing, unexpected or duplicated, or if an id file is absent.
- Workers: the repository is public, so a runner has 4 vCPU and `-n auto` is 4 workers. Ten
  shards keep a run at 18 concurrent jobs, under the 20-job plan limit with the 8 curated jobs.
  Setup before pytest is about 2 minutes per job.

## Changing the number of shards

Change three things together in `.github/workflows/ci.yml`: the matrix list, `SWEEP_SHARDS` and the
job name. The summary reads the shard count from the uploaded stats files, so a matrix and a
`SWEEP_SHARDS` that disagree fail loudly: too few jobs and `check` reports missing ids, too many
and the extra job's `plan` exits non-zero. Re-record the table first if the suite has changed shape
(the plugin writes from the xdist controller only):

    PYTHONPATH=scripts scripts/capped.sh 100 8 python -m pytest -n 8 -q -p no:cacheprovider \
        -p shard_durations_plugin --durations-out=.github/test-durations.json

## Measured on 2026-12-22 and 2026-12-23 UTC (dev `25458c32ef9c`, PR #130)

- Whole tree: 19,476 tests in 685 files; 18,079 worker-seconds; heaviest file
  `fhir4ds/cql/tests/integration/test_conformance_baseline.py` at 935 s.
- Ten shards: 1,817 worker-seconds each; 1,206 to 5,408 tests each.
- Collection by file equals the whole-tree collection exactly (19,476 ids, none missing or
  duplicated).
- The old single job: 1h50m, 2h02m, 2h29m.

## Traps

- Never give the shards' id artifacts a shared name: `merge-multiple: true` would overwrite all
  but one, and the check would pass on a fraction of the sweep.
- The unit tests are `fhir4ds/tests/test_shard_testpaths_wp70.py`; one of them reads the committed
  duration table and deals the recorded ids, so an empty or broken table fails a test.
- The table dates from one recording. A RENAMED heavy file is charged at the default until the
  table is recorded again, so its shard runs long; that costs time and nothing else. Run links
  for every figure on this page are on card WP-70.
- `fhir4ds/tests/test_packaging.py` fails while a new `.py` under `fhir4ds/` is untracked: commit
  before reading a full-sweep result.
