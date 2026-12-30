#!/usr/bin/env bash
# The CI step of the "reference-notebooks" job (RT-F, AMUX-339): run scripts/run_notebooks.py and
# turn its exit status into the job's.
#
#   exit 0  expected == executed == passed           -> the step passes
#   exit 3  a notebook is BLOCKED by a product defect registered under known_defects in
#           docs/notebooks/reference/_notebooks.json -> the step PASSES (the job is green) and is
#           marked BLOCKED: a warning annotation, and the counts in the step summary. It is a green
#           job that does not mean "every notebook passed" - read the counts.
#   anything else                                      -> the step fails
#
# The per-notebook bound is 600 s: the same notebook took 161 s and then hit 300 s on two runs of the
# same 4-vCPU runner class (2026-12-25), so a slow runner is roughly twice a typical one.
# A shell script rather than inline YAML so the Python that writes the summary cannot break the
# workflow's indentation (it did once).
set -uo pipefail

OUT="${RUNNER_TEMP:-/tmp}/notebook-results"
mkdir -p "$OUT"
python scripts/run_notebooks.py --timeout "${NOTEBOOK_TIMEOUT:-600}" --out "$OUT" 2>&1 | tee "$OUT/notebook-run.log"
code=${PIPESTATUS[0]}

# The counts always go to the step summary; a BLOCKED run also leaves a warning annotation, so the
# job's green check is never read as "every notebook passed".
if [ -n "${GITHUB_STEP_SUMMARY:-}" ] && [ -f "$OUT/notebook_results.json" ]; then
  python - "$OUT/notebook_results.json" "$GITHUB_STEP_SUMMARY" "$code" <<'PY' >> "$OUT/notebook-run.log" 2>&1
import json, sys
gate = json.load(open(sys.argv[1]))["gate"]
code = sys.argv[3]
with open(sys.argv[2], "a") as summary:
    summary.write("## Reference notebooks (runner exit %s)\n\n" % code)
    summary.write("expected %d, executed %d, passed %d, blocked %d, failed %d.\n" % (
        gate["counts"]["expected"], gate["counts"]["executed"], gate["counts"]["passed"],
        gate["counts"]["blocked"], gate["counts"]["failed"]))
    if gate["blocked"]:
        summary.write("Blocked by registered product defects (docs/notebooks/reference/_notebooks.json, "
                      "each with a review date): %s. This is not a pass.\n" % ", ".join(gate["blocked"]))
    if gate["failed"]:
        summary.write("Failed: %s\n" % ", ".join(gate["failed"]))
PY
fi
if [ "$code" -eq 3 ]; then
  echo "::warning::reference notebooks: $( [ -f "$OUT/notebook_results.json" ] && python -c 'import json,sys; g=json.load(open(sys.argv[1]))["gate"]; print("expected %d, passed %d, blocked %d: %s" % (g["counts"]["expected"], g["counts"]["passed"], g["counts"]["blocked"], ", ".join(g["blocked"])))' "$OUT/notebook_results.json" ) - BLOCKED by a registered defect, not a pass"
fi

case "$code" in
  0) echo "every declared notebook passed" ;;
  3) echo "notebook run BLOCKED by a registered defect (exit 3): the step passes and is marked BLOCKED in the summary" ;;
  *) echo "the notebook run FAILED (exit $code)"; exit "$code" ;;
esac
