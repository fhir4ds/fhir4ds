"""RT-D stage 3: testgen on the official seeds, with nothing observed treated as expected (AMUX-337).

Three public ``fhir4ds testgen`` commands per measure, each in a subprocess:
``coverage`` (which decisions the official cases exercise), ``generate``
(bounded candidate mutations) and ``replay`` (the recorded edits re-applied).

Two invariants are asserted on every run and are the point of this stage:

* every candidate is ``needs_review`` with ``proposed_expected`` null - testgen
  records what the engine OBSERVED and never labels it;
* replay reproduces every observation: an explicit ``ok`` true, every generated candidate
  accounted for exactly once, no error, ``mismatches`` 0, and a clean coverage before and after
  (``check_replay``); the process exit code alone proves none of that (PR133-R04).

Gold cases live in ``gold_cases.json``. A case asserts nothing until an
independent reviewer signs it (``signoff``); a signed case is evaluated on a
one-patient snapshot through ``fhir4ds workload baseline`` and a disagreement
is a PROBLEM that names its bug-fix card - the expected value is never edited
to pass.
"""

from __future__ import annotations

import json
from pathlib import Path

from . import common

TESTGEN_CLI = "fhir4ds.cli"
# testgen's documented statuses (fhir4ds/testgen/records.py): a candidate awaits review, or its mutation
# was blocked with the evidence. Anything else (an accepted or rejected label) would mean an expectation
# was labelled. Design §4.2 said `needs_review` only; `blocked` is the product's own second status.
ALLOWED_STATUSES = ("needs_review", "blocked")


class StepFailure(common.StageProblem):
    """A step's PROCESS failed (non-zero exit). Only this can be covered by a registered defect that names the step;
    an invariant violation (a labelled candidate, a replay mismatch) never is."""

    def __init__(self, step: str, exit_code: int, detail: str):
        super().__init__(f"{step} exited {exit_code}: {detail}")
        self.step = step
        self.exit_code = exit_code
PERIOD = {"low": "2026-01-01T00:00:00.0", "high": "2026-12-31T00:00:00.0", "lowClosed": True, "highClosed": True}
TESTGEN_PERIOD_NOTE = (
    "The Measurement Period is passed with --parameters: on this tree testgen coverage does not build it "
    "from --period-start/--period-end (FHIR4-174)."
)


def common_args(repo_root: Path, measure_id: str, seeds_dir: Path, populations: dict[str, str]) -> list[str]:
    from .assessment import library_path

    return [
        "--library", str(library_path(repo_root, measure_id)),
        "--include-dir", str(library_path(repo_root, measure_id).parent),
        "--data", str(seeds_dir),
        "--valueset", str(repo_root / "tests/data/ecqm-content-qicore-2025/input/vocabulary/valueset"),
        "--parameters", json.dumps({"Measurement Period": PERIOD}),
        "--populations", json.dumps(populations),
    ]


def check_candidates(document: dict) -> list[dict]:
    """Pure: every violation of "never label an expectation" in a candidates document."""
    candidates = document.get("candidates", document) if isinstance(document, dict) else document
    violations = []
    for candidate in candidates:
        if candidate.get("status") not in ALLOWED_STATUSES:
            violations.append({"id": candidate.get("id"), "status": candidate.get("status")})
        if candidate.get("proposed_expected") is not None:
            violations.append({"id": candidate.get("id"), "proposed_expected": candidate["proposed_expected"]})
    return violations


def check_tests_document(tests: dict) -> list[str]:
    """Pure: ``tests.json`` must be empty until a human writes it."""
    cases = tests.get("cases", tests.get("tests", [])) if isinstance(tests, dict) else tests
    return [case.get("id", "?") for case in cases or []]


def coverage_counts(report: dict) -> dict:
    header = report["header"]
    return {k: header[k] for k in ("decision_points", "supported", "unsupported", "exercised", "evidence_leaves",
                                   "matched_leaves", "patients_observed")}


def _document() -> dict:
    """``known_defects.json`` next to this module."""
    return common.read_json(Path(__file__).with_name("known_defects.json"))


def _registry() -> list[dict]:
    """The registered defects: the ones that may cover a failed process."""
    return _document()["defects"]


def cards_named_by(text: str) -> list[str]:
    """Cards of INTERMITTENT product errors whose signature appears in a failure's text.

    These never cover a failure: the stage stays a PROBLEM. The card is named so the
    failure is attributable on sight.
    """
    return sorted({entry["card"] for entry in _document().get("unregistered", []) if entry["signature"] in text})


def _duckdb_major() -> int:
    import duckdb

    return int(duckdb.__version__.split(".")[0])


def applies(defect: dict, measure_id: str, duckdb_major: int, step: str) -> bool:
    """Pure: does a registry entry cover this step of this measure on this DuckDB major version?"""
    measure = defect["measure"]
    on_measure = measure in ("*", measure_id)
    on_duckdb = "duckdb_major" not in defect or duckdb_major in defect["duckdb_major"]
    return defect["stage"] == "testgen" and defect.get("step") == step and on_measure and on_duckdb


def expired(defect: dict, today: str | None = None) -> bool:
    """Pure: a registry entry past its ``review_by`` date may no longer cover a failure."""
    import datetime

    if "review_by" not in defect:
        return True  # an entry without a review date never covers anything
    day = today or datetime.date.today().isoformat()
    return day > defect["review_by"]


def registered_defect(measure_id: str, text: str, step: str) -> dict | None:
    """The registered defect for this step whose signature appears in the failed process's output."""
    for defect in _registry():
        if applies(defect, measure_id, _duckdb_major(), step) and defect["signature"] in text:
            return defect
    return None


def _candidate_list(document) -> list[dict] | None:
    """The candidates of a candidates document; ``None`` when it is not one."""
    candidates = document.get("candidates", document) if isinstance(document, dict) else document
    if isinstance(candidates, list) and all(isinstance(c, dict) for c in candidates):
        return candidates
    return None


def replay_accounting(candidates_document: dict, replay: dict) -> dict:
    """Pure: the inventory of one replay, counted from the documents (never from ``replayed``)."""
    candidates = _candidate_list(candidates_document) or []
    outcomes = replay.get("outcomes") if isinstance(replay, dict) and isinstance(replay.get("outcomes"), list) else []
    outcomes = [o for o in outcomes if isinstance(o, dict)]
    status = {c.get("id"): c.get("status") for c in candidates}
    counts = {"ok": 0, "skipped": 0, "error": 0, "mismatch": 0}
    for outcome in outcomes:
        if outcome.get("result") in counts:
            counts[outcome["result"]] += 1
    return {"generated": len(candidates), "replayed": len(outcomes), **counts,
            "skipped_blocked": sum(1 for o in outcomes if o.get("result") == "skipped" and status.get(o.get("id")) == "blocked")}


def check_replay(candidates_document: dict, replay: dict | None, coverage_before: dict | None,
                 coverage_after: dict | None) -> list[str]:
    """Pure: everything that keeps a replay from being a complete, clean verification.

    * the verdict must be the Boolean ``true``; a report with ``ok`` false and ``mismatches`` 0 is
      not a pass;
    * exact inventory: the generated candidate ids, unique, equal the replayed ids, unique. A
      candidate the replay dropped, a replayed id that was never generated, a repeated id on either
      side, are each a problem;
    * outcomes are counted by result: ``error`` and ``mismatch`` must be 0; ``skipped`` is allowed
      only for a candidate whose status is ``blocked`` (its mutation was blocked with evidence, so
      there is nothing to replay) and is counted as such; a blocked candidate that was replayed is a
      problem; the report's own ``mismatches`` and ``replayed`` must equal what was counted;
    * zero candidates is not a pass, and neither is a replay in which no candidate was replayed
      (every one blocked): ``ok + error + mismatch == 0`` means nothing was verified;
    * the coverage before and after must be complete documents with no evaluation error and at
      least one observed patient.
    """
    problems = []
    if not isinstance(replay, dict):
        return ["no replay report was written"]
    if replay.get("ok") is not True:
        problems.append(f"the replay verdict is {replay.get('ok')!r}, not an explicit true")
    candidates = _candidate_list(candidates_document)
    if candidates is None:
        problems.append("the candidates document is not a list of candidates")
        candidates = []
    outcomes = replay.get("outcomes")
    if not isinstance(outcomes, list) or not all(isinstance(o, dict) for o in outcomes):
        problems.append("the replay report has no outcomes list")
        outcomes = []
    generated = [c.get("id") for c in candidates]
    replayed = [o.get("id") for o in outcomes]
    for side, ids in (("generated", generated), ("replayed", replayed)):
        if None in ids:
            problems.append(f"a {side} entry has no id")
        problems += [f"{side} id {i!r} appears {ids.count(i)} times"
                     for i in sorted({i for i in ids if ids.count(i) > 1}, key=str)]
    problems += [f"candidate {i!r} was generated but not replayed" for i in generated if i not in replayed]
    problems += [f"replayed id {i!r} was never generated" for i in replayed if i not in generated]
    if not candidates:
        problems.append("zero candidates were generated: the replay verified nothing")
    status = {c.get("id"): c.get("status") for c in candidates}
    counts = {"ok": 0, "skipped": 0, "error": 0, "mismatch": 0}
    for outcome in outcomes:
        result = outcome.get("result")
        if result not in counts:
            problems.append(f"outcome of {outcome.get('id')!r} is {result!r}, not one of {sorted(counts)}")
        elif result == "skipped" and status.get(outcome.get("id")) != "blocked":
            problems.append(f"candidate {outcome.get('id')!r} was skipped although its status is {status.get(outcome.get('id'))!r}")
        elif result != "skipped" and status.get(outcome.get("id")) == "blocked":
            problems.append(f"blocked candidate {outcome.get('id')!r} was replayed as {result!r}")
        else:
            counts[result] += 1
    problems += [f"{counts['error']} replay outcome(s) are errors"] if counts["error"] else []
    problems += [f"{counts['mismatch']} replay mismatch(es)"] if counts["mismatch"] else []
    if replay.get("mismatches") != counts["mismatch"]:
        problems.append(f"the report says mismatches {replay.get('mismatches')!r}, its outcomes hold {counts['mismatch']}")
    non_skipped = sum(counts[k] for k in ("ok", "error", "mismatch"))
    if replay.get("replayed") != non_skipped:
        problems.append(f"the report says replayed {replay.get('replayed')!r}, its outcomes hold {non_skipped} replayed")
    if candidates and not non_skipped:
        problems.append("no candidate was replayed (ok + error + mismatch = 0): the replay verified nothing")
    problems += coverage_problems("coverage", coverage_before)
    problems += coverage_problems("coverage_after", coverage_after)
    return problems


def coverage_problems(label: str, document: dict | None) -> list[str]:
    """Pure: a coverage document must be complete, carry no evaluation error and have observed patients."""
    if not isinstance(document, dict):
        return [f"{label}: no coverage document was written"]
    problems = []
    header = document.get("header")
    if (not isinstance(header, dict) or not isinstance(document.get("decision_points"), list)
            or not isinstance(document.get("observations"), list)):
        problems.append(f"{label}: the document is incomplete (header, decision_points or observations missing)")
    errors = document.get("errors", [])
    if not isinstance(errors, list):
        problems.append(f"{label}: errors is {errors!r}, not a list")
    elif errors:
        problems.append(f"{label}: {len(errors)} evaluation error(s)")
    if isinstance(header, dict) and (type(header.get("patients_observed")) is not int or header["patients_observed"] < 1):
        problems.append(f"{label}: patients_observed is {header.get('patients_observed')!r}: nobody was observed")
    return problems


def run_measure_reported(repo_root: Path, measure_id: str, out_dir: Path, **kwargs) -> tuple[dict | None, dict | None]:
    """``(summary, blocker)``: exactly one is set. A registered defect that no longer reproduces is a PROBLEM."""
    try:
        summary = run_measure(repo_root, measure_id, out_dir, **kwargs)
    except StepFailure as failure:
        log_path = out_dir / measure_id / f"{failure.step}.log"
        log = log_path.read_text(encoding="utf-8") if log_path.exists() else ""
        cards = cards_named_by(log + str(failure))
        if cards:
            # an intermittent product error never covers a failure; it is a PROBLEM that names its card
            raise common.StageProblem(f"{failure} (an intermittent product error tracked as {cards})") from failure
        # Only a failed process can be a registered defect, and only for the step the entry names:
        # a labelled candidate or a replay mismatch is an invariant violation and is never covered.
        if failure.step not in ("coverage", "generate", "replay"):
            raise
        defect = registered_defect(measure_id, log + str(failure), failure.step)
        if defect is None:
            raise
        if expired(defect):
            raise common.StageProblem(
                f"known_defects.json: {defect['card']} was to be reviewed by {defect['review_by']} and still "
                f"reproduces for {measure_id}: renew the entry with a reason or fix the defect") from failure
        return None, {"measure": measure_id, "card": defect["card"], "step": failure.step,
                      "what": defect.get("what", ""), "detail": str(failure)[:300]}
    except common.StageProblem as error:
        cards = cards_named_by(str(error))
        if cards:
            raise common.StageProblem(f"{error} (an intermittent product error tracked as {cards})") from error
        raise
    stale = [d["card"] for d in _registry() if any(applies(d, measure_id, _duckdb_major(), step)
                                                  for step in ("coverage", "generate", "replay"))]
    if stale:
        raise common.StageProblem(f"known_defects.json names {stale} for {measure_id} but the stage passed: remove the entry")
    return summary, None


def run_measure(repo_root: Path, measure_id: str, out_dir: Path, *, max_total: int = 20, max_seeds: int = 66) -> dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    seeds = _seeds_dir(repo_root, measure_id)
    populations = _populations(repo_root, measure_id)
    args = common_args(repo_root, measure_id, seeds, populations)
    coverage = common.run_command(common.module_command(
        TESTGEN_CLI, "testgen", "coverage", *args, "--max-seeds", str(max_seeds), "--out", str(out_dir / "coverage.json")),
        cwd=repo_root)
    (out_dir / "coverage.log").write_text(coverage.stdout + coverage.stderr, encoding="utf-8")
    if coverage.returncode != 0:
        raise StepFailure("coverage", coverage.returncode, f"{measure_id}: {coverage.stderr[-400:]}")
    report = common.read_json(out_dir / "coverage.json")
    coverage_problems_found = coverage_problems("coverage", report)
    if coverage_problems_found:
        raise common.StageProblem(f"{measure_id}: testgen coverage: {coverage_problems_found}")
    generated = common.run_command(common.module_command(
        TESTGEN_CLI, "testgen", "generate", *args, "--max-seeds", str(max_seeds), "--max-total", str(max_total),
        "--out", str(out_dir / "generate")),
        cwd=repo_root)
    (out_dir / "generate.log").write_text(generated.stdout + generated.stderr, encoding="utf-8")
    if generated.returncode != 0:
        raise StepFailure("generate", generated.returncode, f"{measure_id}: see {out_dir / 'generate.log'}")
    violations = check_candidates(common.read_json(out_dir / "generate/candidates.json"))
    labelled = check_tests_document(common.read_json(out_dir / "generate/tests.json"))
    replay = common.run_command(common.module_command(
        TESTGEN_CLI, "testgen", "replay", *args, "--candidates", str(out_dir / "generate/candidates.json"),
        "--out", str(out_dir / "replay")), cwd=repo_root)
    candidates_document = common.read_json(out_dir / "generate/candidates.json")
    after_path = out_dir / "generate/coverage_after.json"
    coverage_after = common.read_json(after_path) if after_path.exists() else None
    replay_path = out_dir / "replay/replay.json"
    replay_report = common.read_json(replay_path) if replay_path.exists() else None
    # the declared result is verified from the documents before the process exit code is read
    problems = check_replay(candidates_document, replay_report, report, coverage_after)
    if problems:
        raise common.StageProblem(f"{measure_id}: the testgen replay does not account for its candidates: {problems}")
    summary = {
        "measure": measure_id,
        "seeds": report["fixtures"],
        "coverage": coverage_counts(report),
        "generated": len(common.read_json(out_dir / "generate/candidates.json").get("candidates", [])),
        "coverage_after": coverage_counts(coverage_after),
        "replay": {k: replay_report[k] for k in ("ok", "replayed", "mismatches")},
        "replay_accounting": replay_accounting(candidates_document, replay_report),
        "labelled_candidates": violations,
        "tests_json_cases": labelled,
        "note": TESTGEN_PERIOD_NOTE,
    }
    if violations or labelled:
        raise common.StageProblem(f"{measure_id}: testgen labelled an expectation ({len(violations)} candidates, "
                                  f"{len(labelled)} tests.json cases); that contradicts INV-F and is a defect to card")
    if replay.returncode != 0:
        raise StepFailure("replay", replay.returncode, f"{measure_id}: see {out_dir / 'replay'}")
    return summary


def _seeds_dir(repo_root: Path, measure_id: str) -> Path:
    from .dqm_stage import measure_dir

    return measure_dir(repo_root, measure_id)


def _populations(repo_root: Path, measure_id: str) -> dict[str, str]:
    from .expected import expected_flags_for_measure

    return {name: name for flags in expected_flags_for_measure(_seeds_dir(repo_root, measure_id)).values() for name in flags}


def load_gold(path: Path) -> list[dict]:
    """The gold cases; a case without its own ``measure`` takes the registry's."""
    registry = common.read_json(path)
    return [{**{"measure": registry["measure"]}, **case} for case in registry["cases"]]


def signed_by_another_reviewer(case: dict) -> bool:
    """Pure: a sign-off is a record naming a reviewer who is not the case's author, with a date."""
    signoff = case.get("signoff")
    return (isinstance(signoff, dict) and bool(signoff.get("reviewer")) and bool(signoff.get("date"))
            and signoff.get("reviewer") != case.get("author"))


def gold_states(cases: list[dict]) -> dict[str, list[str]]:
    """Pure: signed cases (asserted) and pending ones (reported, never asserted)."""
    signed = [c["id"] for c in cases if signed_by_another_reviewer(c)]
    pending = [c["id"] for c in cases if not signed_by_another_reviewer(c)]
    return {"signed": signed, "pending_review": pending}


def run_gold(repo_root: Path, cases: list[dict], out_dir: Path) -> dict:
    """Evaluate every SIGNED case on its one-patient snapshot; unsigned cases are only listed."""
    result = {"states": gold_states(cases), "cases": {}}
    for case in cases:
        if not signed_by_another_reviewer(case):
            continue
        result["cases"][case["id"]] = _run_signed_case(repo_root, case, out_dir / case["id"])
    disagreements = {k: v for k, v in result["cases"].items() if v["disagreements"]}
    if disagreements:
        raise common.StageProblem(
            f"signed gold case(s) disagree with the authored expectation: {sorted(disagreements)}; card the defect, "
            "do not edit the expectation")
    return result


def observe_gold(repo_root: Path, cases: list[dict], out_dir: Path) -> dict:
    """Run EVERY case and report observed against authored - asserting nothing.

    This is the "observed / needs-review" report for cases that have no sign-off yet: a
    difference is a question for the reviewer (wrong authoring, or a defect to card), not a pass
    or a fail.
    """
    report = {}
    for case in cases:
        try:
            report[case["id"]] = _run_signed_case(repo_root, case, out_dir / case["id"])
        except common.StageProblem as error:
            report[case["id"]] = {"error": str(error)[:400]}
    return report


def _vocabulary(repo_root: Path) -> Path:
    return repo_root / "tests/data/ecqm-content-qicore-2025/input/vocabulary/valueset"


PATIENT_REFERENCE_FIELDS = ("subject", "patient", "beneficiary", "for")  # the loader reads Task.for too


def assign_to_case_patient(target: Path) -> dict:
    """Point every clinical resource's Patient reference at the case's one Patient; return what changed.

    Some official cases name one Patient resource but write a different id in their subjects (the
    CMS50 seed here uses ``Patient/8f9f3df4-...`` in its Encounter, ServiceRequests and Coverage
    while its Patient resource is ``2feec6c6-...``). The conformance harness assigns each case's
    resources to that case's Patient when it loads them; the public loader keeps the reference as
    written, so a public evaluation would look for the evidence under a patient that does not
    exist. The same assignment is made here, and every rewrite is returned so it can be recorded.
    """

    files = sorted(target.glob("*.json"))
    patients = [p for p in files if (common.read_json(p) or {}).get("resourceType") == "Patient"]
    if len(patients) != 1:
        raise common.StageProblem(f"{target}: a gold case needs exactly one Patient, found {len(patients)}")
    patient_id = common.read_json(patients[0])["id"]
    rewritten = []
    for path in files:
        document = common.read_json(path)
        if document.get("resourceType") in ("Patient", "Organization", "Practitioner", "PractitionerRole"):
            continue
        changed = False
        for field in PATIENT_REFERENCE_FIELDS:
            reference = (document.get(field) or {}).get("reference")
            if reference is not None and reference != f"Patient/{patient_id}":
                rewritten.append({"resource": f"{document['resourceType']}/{document.get('id')}", "field": field,
                                  "was": reference})
                document[field]["reference"] = f"Patient/{patient_id}"
                changed = True
        if changed:
            common.write_json(path, document)
    return {"evaluated_patient_id": patient_id, "rewritten_references": rewritten}


def build_case_fixture(repo_root: Path, case: dict, target: Path) -> Path:
    """Materialise a gold case: the seed's clinical resources with the case's edits applied.

    The seed's Bundle and MeasureReport files are left out on purpose: nothing in a
    gold case may read the official expectation. Each edit sets top-level fields of one
    resource, named ``Type/id``; a resource that is not in the seed is an error.
    """
    import shutil


    seed = Path(case["seed_case"])
    if not seed.is_absolute():
        seed = repo_root / seed
    if target.exists():
        shutil.rmtree(target)
    target.mkdir(parents=True)
    by_name: dict[str, Path] = {}
    for path in sorted(seed.glob("*.json")):
        document = common.read_json(path)
        if not isinstance(document, dict) or document.get("resourceType") in ("Bundle", "MeasureReport"):
            continue
        shutil.copy(path, target / path.name)
        by_name[f"{document['resourceType']}/{document.get('id')}"] = target / path.name
    for index, edit in enumerate(case.get("edits", [])):
        path = by_name.get(edit["resource"])
        if path is None:
            raise common.StageProblem(f"{case['id']}: edit {index} names {edit['resource']}, which the seed does not hold")
        document = common.read_json(path)
        for pointer, value in edit["set"].items():
            _set_pointer(document, pointer, value)
        common.write_json(path, document)
    return target


def _set_pointer(document: dict, pointer: str, value) -> None:
    parts = pointer.lstrip("/").split("/")
    node = document
    for part in parts[:-1]:
        node = node[part]
    node[parts[-1]] = value


def gold_disagreements(case: dict, actual: dict) -> dict:
    """Pure: where the engine's flags differ from a case's authored expectation.

    Every population the case expects must come back as a real Boolean: an absent flag is not a
    false one, and a non-Boolean cell is an error rather than something to read by truthiness.
    """
    for name, value in actual.items():
        if not isinstance(value, bool):
            raise common.StageProblem(f"{case['id']}: population {name!r} is not a Boolean flag: {value!r}")
    missing = sorted(set(case["expected"]) - set(actual))
    if missing:
        raise common.StageProblem(
            f"{case['id']}: the engine returned no flag for {missing}; an absent flag is not a false one")
    return {name: {"expected": want, "actual": actual[name]} for name, want in case["expected"].items()
            if actual[name] is not want}


def _run_signed_case(repo_root: Path, case: dict, out_dir: Path, *, assert_expected: bool = True) -> dict:
    from .assessment import PERIOD, library_path, valueset_arguments
    from .cohort import build_snapshot

    out_dir.mkdir(parents=True, exist_ok=True)
    fixture_dir = build_case_fixture(repo_root, case, out_dir / "fixture")
    assignment = assign_to_case_patient(fixture_dir)
    snapshot = out_dir / "snapshot.duckdb"
    build_snapshot(fixture_dir, snapshot)
    args = [a for label in sorted(case["expected"]) for a in ("--population", f"{label}={label}")]
    baseline = common.run_command(common.module_command(
        "fhir4ds.cli", "workload", "baseline", str(library_path(repo_root, case["measure"])), "--db", str(snapshot),
        "--workload-id", case["measure"], *args, "--include-dir", str(library_path(repo_root, case["measure"]).parent),
        *valueset_arguments(repo_root, case["measure"], _vocabulary(repo_root), out_dir),
        "--allow-unloaded-valuesets", "--parameter", f"Measurement Period={PERIOD[0]}..{PERIOD[1]}",
        "--output", str(out_dir / "baseline.json")), cwd=repo_root)
    if baseline.returncode != 0:
        raise common.StageProblem(f"{case['id']}: workload baseline exited {baseline.returncode}: {baseline.stderr[-400:]}")
    flags = common.read_json(out_dir / "baseline.json")["flags"]
    if len(flags) != 1:
        raise common.StageProblem(f"{case['id']}: expected one patient in the snapshot, found {len(flags)}")
    actual = next(iter(flags.values()))
    disagreements = gold_disagreements(case, actual)
    return {"expected": case["expected"], "actual": actual, "disagreements": disagreements,
            "card": case.get("card"), **assignment}

def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="testgen on official seeds: coverage, candidates, replay, gold registry")
    parser.add_argument("--repo-root", type=Path, default=Path.cwd())
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--measures", default="CMS125,CMS50")
    parser.add_argument("--max-total", type=int, default=20)
    parser.add_argument("--gold", type=Path, default=Path(__file__).with_name("gold_cases.json"))
    parser.add_argument("--observe-gold", action="store_true",
                        help="also run every gold case and report observed against authored, asserting nothing")
    parser.add_argument("--skip-generate", action="store_true", help="coverage only (for quick smoke)")
    args = parser.parse_args(argv)
    try:
        args.repo_root = common.require_repo_root(args.repo_root)
    except common.StageProblem as error:
        print(f"PROBLEM: {error}")
        return 2
    args.out = args.out.resolve()  # product commands run with other working directories: never a relative output path
    try:
        summary = {"measures": {}, "gold": None}
        for measure_id in args.measures.split(","):
            measure_summary, blocker = run_measure_reported(args.repo_root, measure_id, args.out / measure_id,
                                                             max_total=args.max_total)
            summary["measures"][measure_id] = measure_summary
            if blocker:
                summary.setdefault("blocked", []).append(blocker)
        summary["gold"] = run_gold(args.repo_root, load_gold(args.gold), args.out / "gold")
        if args.observe_gold:
            summary["gold_observed"] = observe_gold(args.repo_root, load_gold(args.gold), args.out / "gold_observed")
    except (common.StageProblem, ValueError, KeyError) as error:
        print(f"PROBLEM: {error}")
        return 1
    common.write_json(args.out / "testgen_summary.json", summary)
    print(json.dumps({m: ({"coverage": r["coverage"], "generated": r["generated"], "replay": r["replay"]} if r else None)
                      for m, r in summary["measures"].items()}, indent=2, sort_keys=True))
    print("gold:", summary["gold"]["states"])
    for measure_id, r in summary["measures"].items():
        if r is None:
            print(f"{measure_id}: BLOCKED (see 'blocked')")
    if summary.get("blocked"):
        print("BLOCKED by registered defect(s): " + ", ".join(f"{b['measure']} ({b['card']})" for b in summary["blocked"]))
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
