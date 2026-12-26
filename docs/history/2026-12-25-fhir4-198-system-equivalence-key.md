# FHIR4-198: the workload assessment's system comparison folds one side only (2026-12-25)

A dated record. The rule that follows from it is in `fhir4ds/workload/AGENTS.md`.

## What was wrong

`assess._system_test` compared a record's code system with the declared one. For the equivalent
operators (`~`, `~in`) it folded the RECORD's system to lower case and quoted the DECLARED system
verbatim. So a named-code equivalence predicate never matched when the declared system's URL
contained an upper-case letter, which every `http://terminology.hl7.org/CodeSystem/...` URL does.
The requirement then read as unmet and its findings as not relevant, silently.

## The normative text (CQL 1.5, May 2019 STU4, Appendix B)

Source: https://cql.hl7.org/2019May/09-b-cqlreference.html, verbatim.

§5.3 Equivalent: "For string values, equivalence returns true if the strings are the same value
while ignoring case and locale, and normalizing whitespace." and "For Code values, equivalence is
defined based on the code and system elements only."

§12.6 Equivalent: "The equivalent (~) operator for Code values returns true if the code and system
elements are equivalent."

The rule is stated on the pair, so the system folds on both sides. Equality (`=`) stays exact.

## The fix

`assess._system_test` applies the string-equivalence key to the declared system's spellings as
well as to the record's, and the SNOMED module pattern now reaches the record through the same
key. The two keys agree for ASCII only; a system is a URI or an OID and never carries non-ASCII
case folding.

## What the fix changes in RT-C's assessment (base `d634fa71d97` against the fix)

Measured through RT-C's own path: `official_run` for CMS125 and CMS50, `cohort_run` over the
records of all 56 CMS122 case directories (220 records; CMS122 has no entry in `OFFICIAL_CASES`).
Of 1,430 requirements compared, 8 change `matching_records`; every status stays `assessed`. The first row of the
table below covers two requirements (the original and the corrupted run), so seven rows list eight changes.

| Run | Requirement | System | `matching_records` |
|---|---|---|---|
| official CMS125, original and corrupted runs (2 requirements) | `1662ebf7d7c1` Observation.category `~` | observation-category | 0 → 1 (the mammogram) |
| cohort CMS125 | `1e31bff7e238` Condition.clinicalStatus `~` | condition-clinical | 0 → 66 (55 patients) |
| cohort CMS125 | `8a5af543adec` Condition.clinicalStatus `~` | condition-clinical | 0 → 66 (55 patients) |
| cohort CMS122 | `0e1d22138b51` Encounter.type `~` | HCPCS | 0 → 1 |
| cohort CMS122 | `68a74eec91fc` Encounter.type `~` | HCPCS | 0 → 1 |
| cohort CMS122 | `74716d3bacca` Condition.clinicalStatus `~` | condition-clinical | 0 → 66 (55 patients) |
| cohort CMS122 | `a69ac99042eb` Condition.clinicalStatus `~` | condition-clinical | 0 → 66 (55 patients) |

The new answer is right in every row: the records carry those systems exactly, so each was a
false "no match" before. CMS50 changes nothing. `findings.json`, `findings.csv`, `baseline.json`
and `summary.json` are identical before and after; `workload_coverage.csv` / `.json` and
`index.html` carry these counts.

## Re-running the measurement

Run the first script on a checkout of the base and on one of the fix, then the second on the two
output directories. They need the QI-Core fixture tree (`tests/data/ecqm-content-qicore-2025`).

```
python f198_rtc.py <checkout_root> <out_dir>
python f198_rtc_diff.py <out_base> <out_head> official/assessment.json cohort122/assessment.json
```

### `f198_rtc.py`

```python
"""FHIR4-198 CR-198-02: RT-C assessment on the three measures RT-C assesses, through RT-C's own path.

usage: python f198_rtc.py <checkout_root> <out_dir>
 - official_run(): CMS125 and CMS50 on their official cases (the `--official` CLI path)
 - cohort_run(): CMS122 on its official numerator case's records (the `--clinical` CLI path)
 - the extraction of every named-code ~ / ~in predicate and whether its system has upper-case letters
"""
import json
import sys
from pathlib import Path

root, out = Path(sys.argv[1]), Path(sys.argv[2])
sys.path[:0] = [str(root), str(root / "examples" / "reference-workflows")]
from rt_c.workload import MEASURES, cohort_run, official_gold, official_run, options  # noqa: E402
from fhir4ds.workload import RequirementKind  # noqa: E402

qicore = root / "tests/data/ecqm-content-qicore-2025/input"
out.mkdir(parents=True, exist_ok=True)
extract = {}
for measure in MEASURES:
    opts = options(measure, qicore)
    rows = []
    terms = {t.terminology.id: t.terminology for t in opts["contract"].requirements
             if t.kind is RequirementKind.TERMINOLOGY and t.terminology is not None}
    for r in opts["contract"].requirements:
        p = r.predicate
        if r.kind is RequirementKind.PREDICATE and p is not None and p.operator in ("~", "~in", "!~") \
                and p.value.type == "code":
            rows.append({"id": r.id[:12], "path": r.element_path, "op": p.operator,
                         "system": terms[p.value.items[0].value].system,
                         "upper": any(c.isupper() for c in (terms[p.value.items[0].value].system or ""))})
    extract[measure] = rows
    print(measure, "named-code equivalence predicates:", len(rows),
          "with upper-case system:", sum(x["upper"] for x in rows))
    for x in rows:
        if x["upper"]:
            print("   ", x)
(out / "extract.json").write_text(json.dumps(extract, indent=2))
official_run(qicore, out / "official")
records, expected, n = [], [], 0
for case in sorted((qicore / "tests/measure" / MEASURES["CMS122"]).iterdir()):
    if case.is_dir():
        n += 1
        r, e = official_gold(case)
        records.extend(r); expected.append(e)
hcpcs = "http://www.cms.gov/Medicare/Coding/HCPCSReleaseCodeSets"
print("CMS122: all", n, "case directories,", len(records), "records; records with an exact HCPCS system:",
      sum(1 for r in records if json.dumps(r).count('"system": "%s"' % hcpcs)),
      "with the system in any other case-spelling:",
      sum(1 for r in records if hcpcs.lower() in json.dumps(r).lower()) - sum(1 for r in records if json.dumps(r).count('"system": "%s"' % hcpcs)))
cohort_run(qicore, records, out / "cohort122")
print("done")
```

### `f198_rtc_diff.py`

```python
import json, sys
from pathlib import Path
base, head = Path(sys.argv[1]), Path(sys.argv[2])
def load(p): return {r["requirement_id"]: r for r in json.loads(p.read_text())["requirements"]}
total = changed = 0
for rel in sys.argv[3:]:
    b, h = load(base / rel), load(head / rel)
    assert b.keys() == h.keys(), rel
    for k in sorted(b):
        total += 1
        if b[k] != h[k]:
            changed += 1
            print(rel, k[:12], b[k]["kind"], b[k]["resource_type"], b[k].get("element_path"), b[k].get("predicate", {}) and b[k]["predicate"])
            print("    status", b[k]["status"], "->", h[k]["status"], "| matching_records", b[k]["matching_records"], "->", h[k]["matching_records"], "| patients", b[k]["matching_patients"], "->", h[k]["matching_patients"])
print("requirements compared", total, "changed", changed)
```

## Consequence for FHIR4-191's official test

`test_missing_field_candidates_official.py::test_cms125_official_mammogram_without_status`
pinned the numerator's status candidate as `blocked_by_present_values` with the
`category ~ "imaging"` sibling under `present_not_satisfying`: the mammogram
carries that category, but the one-sided system fold made the assessment answer
0 for it, and the test recorded that (CR-01, `evidence/cr01_probe.py`). With
this fix both sides go through the equivalence key, the category sibling is
satisfied, and the candidate is `unknown` — what the FHIR4-191 design expected
— because the temporal predicates on `effective[x]` are `partial`
(unevaluated). The test now asserts exactly that: `present_not_satisfying ==
()`, the category sibling under `satisfied`, `sufficiency is UNKNOWN`, the
temporal siblings unevaluated, the op unchanged; the replay beside it still
confirms (numerator false -> true). The control on `origin/dev` (`db90e4050b1`)
passed the same file.
