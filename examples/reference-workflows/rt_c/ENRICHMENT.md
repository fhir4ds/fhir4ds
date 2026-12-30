# RT-C terminology enrichment

Run from the repository root with the worktree and reference workflow directory on
`PYTHONPATH` and use a fresh **private, local** output directory. The real terminology
service was merged in medterm4ds PR #35. At the measured dev revision the
fhir4ds terminology extra pinned `medterm4ds>=0.0.17,<0.0.18`, while the service
was on medterm4ds dev at version 0.0.18, so the released dependency did not
exercise the engine path (FHIR4-158). The measured optional run used the
separate medterm4ds source checkout at `1d8859f` and the fhir4ds dev worktree.
Since 2026-12-27 the extra pins `medterm4ds>=0.0.18,<0.0.19` (verified against
the local 0.0.18 wheel on 2026-12-27 and against the published wheel from PyPI on 2026-12-28,
same sha256).

```bash
PYTHONPATH="$PWD:$PWD/examples/reference-workflows:$MEDTERM_DEV/src" \
  scripts/capped.sh 100 4 python3 -m rt_c.enrichment \
  --out /path/to/new-private-output \
  --linked-snapshot /path/to/rt-b/snapshot
```

To include the local terminology throughput sample, add
`--terminology-db /path/to/authorized/umls_current.duckdb`. The workflow opens
the database read-only via the existing enrichment CLI. It takes the first
ten coded resources per resource type in source order. Run this option only
within the licensed environment. The output directory will contain mapping
evidence for the supplied database. Keep it local.

The offline reference workflow pytest job tests the public consumer boundary
and independent scoring, without importing the optional terminology service.
The engine command above exercises the real producer and consumer. Its
fixture gate returns a failure while the tracked defects below remain; the
full results are written for investigation.

## Fixture truth and outputs

The inherited synthetic terminology database consists of invented rows, and the
new ambiguous NDC uses two RxNorm atoms sharing the same invented attribute.
The authored fixture in `enrichment.py` specifies the outcome and target for
each coding before evaluating it. The duplicate ICD occurrence, undotted ICD
spelling, old declared version, missing local code and unknown system exercise
different interface conditions. The candidate-only run uses the same inputs
with automatic additions disallowed.

Review `automatic/gold_diff.json` and `candidate/gold_diff.json` for
patient/resource attribution, outcome, lookup spelling, source preservation,
expected additions and mapping provenance. `scores.csv` reports independent
TP/FP/FN counts by source and target system at distinct-source-code-version and
occurrence granularities. `enrichment_run.json` and `conceptmap.json` are
the existing product's outputs. The summary records per-rule finding counts,
both content digests, actual CLI wall time (including startup), throughput,
and failure-injection and rerun results. Rates for distinct lookups use
normalized source keys; the reviewed distinct source spelling count in the
score table can therefore be larger.

The mapping oracle covers 15 occurrences, 14 distinct authored
system/code/version tuples and 13 normalized lookup keys. On the first
measured fixture run, every expected outcome and source/target mapping
agreed. Six automatic additions were expected and observed, with zero
unexpected additions or missed expected additions on these reviewed
occurrences. The candidate-only run proposed six targets and added none.
Across both runs every source survived and the output and findings repeated
identically, with zero newly added codings on either rerun. The exact
finding-rule counts were eight in the automatic run and fourteen in the
candidate-only run, with zero missed or unexpected findings. These counts
apply only to the invented fixture. Since `terminology.version-mismatch` was
removed on 2026-12-28 (a declared version is no longer a finding; expected
and actual both dropped it), the same run gives seven and thirteen.

## Linked snapshot observation

The RT-B manifest was verified on the 42-patient Synthea cohort. All 20,326
occurrences were passed to enrichment, comprising 17,371 clinical resources,
2,892 claims resources and 63 Linkage resources. One repeated logical
resource identity was retained. The fixture terminology answered 20,759
coding occurrences across 864 lookup keys. The observed outcomes were
20,398 unresolved, 352 invalid-code and nine validated. This is a measure
of fixture coverage on a different corpus. There are no independent clinical
mapping labels on these 20,759 occurrences.

The first linked run took 5.96 seconds including CLI startup (145 distinct
lookup keys/second and 3,484 occurrences/second) with DuckDB 1.5.6 and a
four-CPU cap. The source file was unchanged.

## Reproduced gaps

- AMUX-347. Two identical source codings within a single CodeableConcept
  produce two identical derived codings on the first application; one is
  expected. The second application produces none. The source codings survive.
  Fixed in fhir4ds: the apply-plan dedup scope is now the containing
  CodeableConcept, so the strict assertion is enabled rather than xfail.
- AMUX-348. The public enrichment measurement's distinct outcome agreement
  exceeds 100% when a source occurs more than once. On the fixture ICD to
  SNOMED pair, the public unversioned gold projection reports two expected
  distinct codes and three agreeing occurrences, or 150%. The independent
  score table retains the independently specified occurrence and distinct
  denominators. Fixed in fhir4ds: ``outcome_agreement`` now counts distinct
  gold keys (one unit with the denominator), and the occurrence-level ratio
  is reported separately as ``outcome_agreement_occurrences``; the strict
  assertion is enabled.
- AMUX-349. A producer contract includes its release verification state.
  Parsing the payload in fhir4ds drops that state. The fixture is unmanifested
  and its recorded release label is therefore not proof of a verified release.
  The runner separately records the producer's database snapshot status.
  Fixed in fhir4ds: ``release_verification`` is preserved through the typed
  contract answer, the run record (replay included) and a ConceptMap
  extension; an older response without the field reads as ``unverified``
  and a manifest-mismatched release is refused before anything is applied.
  The strict assertion is enabled.
- FHIR4-158. The published dependency pin prevents installing the merged
  terminology service with the ordinary terminology extra. The engine
  measurements here use the explicitly identified dev source.

The strict expected-failure assertions in the offline suite retain the
correct expected behavior for the remaining open cards. No fixes to the
engine or its expected values are included in this workflow.

## Shared 100-patient rerun and local authorized sample

On the later RT-A/RT-B 100-patient snapshot (dev `1e80c1071a8`), the manifest
verified 29,508 clinical resources, 5,589 claims resources and 150 Linkage
resources, for 35,247 resource occurrences. With the invented terminology,
36,168 coding occurrences and 1,081 distinct lookup keys were measured:
35,642 unresolved, 508 invalid-code and 18 validated. The first invocation
took 9.17 seconds including startup. Source and rerun integrity passed.

The bounded local authorized run sampled 90 coded resources (ten each across
nine resource types), containing 96 coding occurrences and 53 distinct lookup
keys. The observed outcomes were 90 validated, four unresolved, one inactive
and one invalid-code. The invocation took 2.85 seconds including startup.
There were zero added codings, and source preservation, unchanged findings
and output digest on repeat all passed. No independently reviewed mapping
labels exist for these local observations. The producer reported
`manifest_mismatch`: its database manifest was `2026AA` while the release
label was `2026.12.9.1`. This is specifically recorded as unverified release
identity, consistent with AMUX-349; the sample cannot establish accuracy for
either release.

The final fixture still exits nonzero because the three known product defects
remain open. All seven malformed-response refusals preserved inputs, and all
four transaction checks preserved the previously published output set,
including an injected OS replace failure during publication. The generated
report files and output directory had modes 0600 and 0700 respectively.
