#!/usr/bin/env bash
# The CI step of the "reference-notebooks" job (RT-F, AMUX-339): run scripts/run_notebooks.py and
# turn its exit status into the job's.
#
#   exit 0  expected == executed == passed           -> the step passes
#   exit 3  a notebook is BLOCKED by a product defect registered under known_defects in
#           docs/notebooks/reference/_notebooks.json -> the step passes and says so in the step
#           summary (it is never reported as a pass)
#   anything else                                      -> the step fails
#
# A shell script rather than inline YAML so the Python that writes the summary cannot break the
# workflow's indentation (it did once).
set -uo pipefail

OUT="${RUNNER_TEMP:-/tmp}/notebook-results"
mkdir -p "$OUT"
python scripts/run_notebooks.py --timeout 300 --out "$OUT" 2>&1 | tee "$OUT/notebook-run.log"
code=${PIPESTATUS[0]}

if [ "$code" -eq 3 ] && [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
  python - "$OUT/notebook_results.json" "$GITHUB_STEP_SUMMARY" <<'PY' >> "$OUT/notebook-run.log" 2>&1
import json, sys
gate = json.load(open(sys.argv[1]))["gate"]
with open(sys.argv[2], "a") as summary:
    summary.write("## Reference notebooks: BLOCKED by a registered product defect (exit 3)\n\n")
    summary.write("expected %d, executed %d, passed %d, blocked %d. Blocked notebooks: %s. "
                   "The defect is registered in docs/notebooks/reference/_notebooks.json with a review "
                   "date; this is not a pass.\n" % (gate["counts"]["expected"], gate["counts"]["executed"],
                                                   gate["counts"]["passed"], gate["counts"]["blocked"],
                                                   ", ".join(gate["blocked"])))
PY
fi

case "$code" in
  0) echo "every declared notebook passed" ;;
  3) echo "notebook run BLOCKED by a registered defect (exit 3): see the summary" ;;
  *) echo "the notebook run FAILED (exit $code)"; exit "$code" ;;
esac
