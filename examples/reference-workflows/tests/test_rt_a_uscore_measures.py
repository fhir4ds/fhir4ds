"""CMS69, CMS130, CMS124, CMS125 and CMS50 derived from source files, refereed by the official cases.

`rt_a.gold` reads the CQL's requirements off the resources; nothing here consults the engine.
For every official case of each measure the derived initial-population and numerator flags
must equal the case's MeasureReport, and must be decided (never null). A tiny hand-built
slice pins each requirement on its own.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from rt_a import crosswalk, gold

ROOT = Path(__file__).resolve().parents[1]
REPO = ROOT.parents[1]
US_CORE = REPO / "tests/data/dqm-content-cms-2025/input/tests/measure"
QI_CORE = REPO / "tests/data/ecqm-content-qicore-2025/input/tests/measure"
# measure -> (library its cases are filed under, the directory of those cases, how many cases)
MEASURES = {
    "CMS69": ("CMS69FHIRPCSBMIScreenAndFollowUp", US_CORE, 63),
    "CMS130": ("CMS130FHIRColorectalCancerScrn", US_CORE, 64),
    "CMS124": ("CMS124FHIRCervicalCancerScreen", US_CORE, 34),
    "CMS125": ("CMS125FHIRBreastCancerScreening", QI_CORE, 66),
    "CMS50": ("CMS50FHIRCRLReceiptofSpecialistReport", QI_CORE, 33),
}
SNOMED = "http://snomed.info/sct"
LOINC = "http://loinc.org"

pytestmark = pytest.mark.integration


@pytest.fixture(scope="module")
def membership():
    return gold.Membership(gold.checkout_valuesets(REPO))


def _flatten(document: dict) -> list[dict]:
    """A resource, or every resource of a (nested) Bundle; a MeasureReport is returned separately."""
    kind = document.get("resourceType")
    if kind == "Bundle":
        found: list[dict] = []
        for entry in document.get("entry", []):
            found.extend(_flatten(entry["resource"]))
        return found
    return [document]


def _case(case: Path) -> tuple[list[dict], dict[str, int]]:
    """The case's resources and its expected population counts, read the way the referee reads them.

    `fhir4ds/dqm/tests/conformance/database.py` reads `tests-<case>-bundle.json` when the measure directory
    holds one (every non-Patient resource of the case under the case's patient id), else the case directory.
    """
    bundle = case.parent / f"tests-{case.name}-bundle.json"
    documents = [json.loads(path.read_text()) for path in ([bundle] if bundle.is_file() else sorted(case.glob("*.json")))]
    resources, expected = [], {}
    for document in documents:
        for item in _flatten(document):
            if item["resourceType"] == "MeasureReport":
                expected = {p["code"]["coding"][0]["code"]: p["count"] for g in item["group"] for p in g["population"]}
            else:
                resources.append(item)
    return resources, expected


def _derive(measure: str, resources: list[dict], membership: gold.Membership) -> dict:
    patient = next(r for r in resources if r["resourceType"] == "Patient")
    # the referee's convention (fhir4ds/dqm/tests/conformance/database.py loads every non-Patient resource of a
    # case under the case's patient id): six CMS50 cases carry subject references to a patient that is not in the
    # case, so grouping by the reference would drop their evidence
    owned = [r for r in resources if r["resourceType"] != "Patient"]
    return gold.MEASURES[measure]["derive"](patient, owned, membership)


@pytest.mark.parametrize("measure", sorted(MEASURES))
def test_every_official_case_agrees_with_the_derivation(measure, membership):
    library, directory, count = MEASURES[measure]
    assert directory.is_dir(), f"{directory} is missing: initialise tests/data/dqm-content-cms-2025"
    assert (directory / library).is_dir(), directory / library
    cases = sorted(p for p in (directory / library).iterdir() if p.is_dir())
    assert len(cases) == count
    compared = agreed = 0
    positives = 0
    for case in cases:
        resources, expected = _case(case)
        mine = _derive(measure, resources, membership)
        for code, key in (("initial-population", "initial_population"), ("denominator", "denominator"), ("numerator", "numerator")):
            assert mine[key] is not None, f"{case.name}: {key} is not decided"
            compared += 1
            agreed += bool(expected[code]) == mine[key]
            positives += bool(expected[code]) and code == "initial-population"
        # exclusions: compared only where the derivation is decided (Hospice / Palliative Care are not derived)
        if mine["denominator_exclusions"] is not None:
            compared += 1
            agreed += bool(expected["denominator-exclusion"]) == mine["denominator_exclusions"]
    assert compared == agreed, f"{measure}: {compared - agreed} of {compared} flags disagree"
    assert positives >= 10, f"{measure}: the official cases carry {positives} initial-population positives; the check must see both outcomes"


def _code(measure: str, criterion: str, membership: gold.Membership, system: str | None = None) -> tuple[str, str]:
    """One (system, code) of a criterion, straight from the committed expansion."""
    oid = gold.VALUESETS[measure][criterion][0]
    expansion = membership.expansion(oid)
    assert expansion, f"{criterion} has no expansion in this checkout"
    return min(p for p in expansion if system is None or p[0] == system)


def _patient(pid: str, birth: str, sex: str = "female") -> dict:
    return {"resourceType": "Patient", "id": pid, "birthDate": birth, "gender": sex, "extension": [{"url": gold.US_CORE_SEX, "valueCode": "248152002" if sex == "female" else "248153007"}]}


def _encounter(pid: str, day: str, code: str = "185349003", cls: str = "AMB") -> dict:
    return {"resourceType": "Encounter", "id": f"enc-{day}", "status": "finished", "class": {"code": cls}, "type": [{"coding": [{"system": SNOMED, "code": code}]}], "subject": {"reference": f"Patient/{pid}"}, "period": {"start": f"{day}T10:00:00Z", "end": f"{day}T11:00:00Z"}}


def _bmi(pid: str, day: str, value: float) -> dict:
    return {"resourceType": "Observation", "id": f"bmi-{day}-{value}", "meta": {"profile": ["http://hl7.org/fhir/us/core/StructureDefinition/us-core-bmi"]}, "status": "final", "code": [{"coding": [{"system": LOINC, "code": "39156-5"}]}], "subject": {"reference": f"Patient/{pid}"}, "effectiveDateTime": f"{day}T10:00:00Z", "valueQuantity": {"value": value, "unit": "kg/m2", "code": "kg/m2", "system": "http://unitsofmeasure.org"}}


def _codings(system: str, code: str) -> list[dict]:
    return [{"coding": [{"system": system, "code": code}]}]


def test_cms69_each_requirement_on_its_own(membership):
    weight_system, weight_code = _code("CMS69", "meds_high", membership, "http://www.nlm.nih.gov/research/umls/rxnorm")
    obesity_system, obesity_code = _code("CMS69", "overweight", membership, "http://hl7.org/fhir/sid/icd-10-cm")
    underweight_system, underweight_code = _code("CMS69", "underweight", membership, "http://hl7.org/fhir/sid/icd-10-cm")
    medication_system, medication_low = _code("CMS69", "meds_low", membership, "http://www.nlm.nih.gov/research/umls/rxnorm")
    pregnancy = _code("CMS69", "pregnancy", membership, SNOMED)
    adult, minor = _patient("p1", "1986-05-01", "male"), _patient("p2", "2015-05-01", "male")

    def derive(patient, *owned):
        return gold.cms69(patient, list(owned), membership)

    normal = derive(adult, _encounter("p1", "2026-03-02"), _bmi("p1", "2026-03-02", 22.0))
    assert (normal["initial_population"], normal["numerator"], normal["numerator"]) == (True, True, True)
    high = derive(adult, _encounter("p1", "2026-03-02"), _bmi("p1", "2026-03-02", 27.5))
    assert (high["bmi_high"], high["high_bmi_follow_up"], high["numerator"]) == (True, False, False), "a high BMI without any follow-up is in the denominator and not in the numerator"
    medicated = derive(adult, _encounter("p1", "2026-03-02"), _bmi("p1", "2026-03-02", 27.5), {"resourceType": "MedicationRequest", "status": "active", "intent": "order", "medicationCodeableConcept": _codings(weight_system, weight_code)[0], "reasonCode": _codings(obesity_system, obesity_code), "authoredOn": "2026-03-02T12:00:00Z", "subject": {"reference": "Patient/p1"}})
    assert medicated["numerator"] is True, "a medication for above-normal BMI justified by an obesity code is a follow-up"
    coded_only = derive(adult, _encounter("p1", "2026-03-02"), _bmi("p1", "2026-03-02", 27.5), {"resourceType": "MedicationRequest", "status": "active", "intent": "order", "medicationCodeableConcept": _codings(weight_system, weight_code)[0], "reasonCode": _codings(obesity_system, "Z00.00"), "authoredOn": "2026-03-02T12:00:00Z"})
    assert coded_only["numerator"] is False, "the medication alone, without the overweight justification, is no follow-up"
    underweight_condition = {"resourceType": "Condition", "id": "c2", "code": _codings(underweight_system, underweight_code), "subject": {"reference": "Patient/p1"}, "onsetDateTime": "2025-01-01T00:00:00Z", "recordedDate": "2025-01-01"}

    def underweight_medication(authored: str, reason: list[dict]) -> dict:
        return {"resourceType": "MedicationRequest", "status": "active", "intent": "order", "medicationCodeableConcept": _codings(medication_system, medication_low)[0], "reasonCode": reason, "authoredOn": authored, "subject": {"reference": "Patient/p1"}}

    by_code = derive(adult, _encounter("p1", "2026-03-02"), _bmi("p1", "2026-03-02", 17.0), underweight_medication("2025-06-01T12:00:00Z", _codings(underweight_system, underweight_code)))
    assert by_code["low_bmi_follow_up"] is True, "a reason code in Underweight justifies the medication without a date condition"
    justified_by_condition = derive(adult, _encounter("p1", "2026-03-02"), _bmi("p1", "2026-03-02", 17.0), underweight_medication("2025-06-01T12:00:00Z", []), underweight_condition)
    assert justified_by_condition["low_bmi_follow_up"] is False, "a below-normal follow-up justified by a condition must itself be ordered in the period"
    in_period = derive(adult, _encounter("p1", "2026-03-02"), _bmi("p1", "2026-03-02", 17.0), underweight_medication("2026-03-10T12:00:00Z", []), underweight_condition)
    assert in_period["low_bmi_follow_up"] is True and in_period["numerator"] is True
    virtual = derive(adult, _encounter("p1", "2026-03-02", cls="VR"), _bmi("p1", "2026-03-02", 22.0))
    # the Numerator definition does not condition on the population: a normal BMI makes it true even without a
    # qualifying encounter (CMS69FHIRPCSBMIScreenAndFollowUp.cql:59-62); attribution is the separate layer
    assert virtual["initial_population"] is False and virtual["numerator"] is True, "a virtual encounter does not qualify for the population; the numerator definition stands on its own"
    child = derive(minor, _encounter("p2", "2026-03-02"), _bmi("p2", "2026-03-02", 22.0))
    assert child["initial_population"] is False, "under 18 at the encounter"
    outside = derive(adult, _encounter("p1", "2025-03-02"), _bmi("p1", "2026-03-02", 22.0))
    assert outside["initial_population"] is False and outside["numerator"] is True, "the encounter must be in the period; the numerator definition does not depend on it"
    unperformed = derive(adult, _encounter("p1", "2026-03-02"), {**_bmi("p1", "2026-03-02", 22.0), "status": "entered-in-error"})
    assert unperformed["numerator"] is False, "isObservationBMI requires final, amended or corrected"
    pregnant = derive(adult, _encounter("p1", "2026-03-02"), _bmi("p1", "2026-03-02", 22.0), {"resourceType": "Condition", "id": "c1", "clinicalStatus": {"coding": [{"code": "active"}]}, "verificationStatus": {"coding": [{"code": "confirmed"}]}, "code": _codings(*pregnancy)[0], "subject": {"reference": "Patient/p1"}, "onsetDateTime": "2026-02-01T00:00:00Z", "recordedDate": "2026-02-01"})
    assert pregnant["denominator_exclusions"] is True and pregnant["pregnant_during_period"] is True
    assert normal["denominator_exclusions"] is None, "Hospice and palliative care are not derived: null, not false"


def test_cms130_each_requirement_on_its_own(membership):
    colonoscopy = _code("CMS130", "colonoscopy", membership, SNOMED)
    patient = _patient("p1", "1976-05-01", "male")
    base = [_encounter("p1", "2026-03-02")]
    assert gold.cms130(patient, base, membership)["initial_population"] is True
    assert gold.cms130(_patient("p1", "1981-05-01", "male"), base, membership)["initial_population"] is False, "under 46 at the end of the period"
    assert gold.cms130(_patient("p1", "1951-01-01", "male"), base, membership)["initial_population"] is True and gold.cms130(_patient("p1", "1950-12-31", "male"), base, membership)["initial_population"] is False, "75 on the last day of the period, 76 for a birthday one day earlier"
    assert gold.cms130(patient, [], membership)["initial_population"] is False, "no encounter in the period"

    def procedure(status: str, day: str, code=colonoscopy):
        return {"resourceType": "Procedure", "id": f"proc-{status}-{day}", "status": status, "code": _codings(*code), "subject": {"reference": "Patient/p1"}, "performedPeriod": {"start": f"{day}T10:00:00Z", "end": f"{day}T11:00:00Z"}}

    recent = gold.cms130(patient, [*base, procedure("completed", "2020-06-01")], membership)
    assert (recent["colonoscopy_within_9_years"], recent["numerator"]) == (True, True), "nine years back reaches 2017-01-01"
    too_old = gold.cms130(patient, [*base, procedure("completed", "2016-12-31")], membership)
    assert (too_old["colonoscopy_within_9_years"], too_old["numerator"]) == (False, False)
    planned = gold.cms130(patient, [*base, procedure("planned", "2026-02-01")], membership)
    assert planned["numerator"] is False, "isProcedurePerformed requires status completed"
    other_code = _code("CMS130", "total_colectomy", membership, SNOMED)
    not_a_screen = gold.cms130(patient, [*base, procedure("completed", "2026-02-01", other_code)], membership)
    assert not_a_screen["numerator"] is False and not_a_screen["total_colectomy"] is True
    lab = _code("CMS130", "fobt", membership, LOINC)
    with_value = gold.cms130(patient, [*base, {"resourceType": "Observation", "status": "final", "code": _codings(*lab), "effectiveDateTime": "2026-04-01T00:00:00Z", "valueString": "negative"}], membership)
    without = gold.cms130(patient, [*base, {"resourceType": "Observation", "status": "final", "code": _codings(*lab), "effectiveDateTime": "2026-04-01T00:00:00Z", "dataAbsentReason": {"text": "unknown"}}], membership)
    assert (with_value["fobt_in_period"], with_value["numerator"], without["fobt_in_period"]) == (True, True, False), "a laboratory test must carry a value"
    assert with_value["denominator_exclusions"] is None


def test_cms124_needs_the_us_core_sex_extension(membership):
    pap = _code("CMS124", "pap", membership, LOINC)
    base = [_encounter("p1", "2026-03-02"), {"resourceType": "Observation", "status": "final", "code": _codings(*pap), "effectiveDateTime": "2024-06-01T00:00:00Z", "valueString": "negative"}]
    woman = gold.cms124(_patient("p1", "1990-05-01"), base, membership)
    assert (woman["initial_population"], woman["pap_within_3_years"], woman["numerator"]) == (True, True, True)
    synthea_like = gold.cms124({**_patient("p1", "1990-05-01"), "extension": [{"url": gold.US_CORE_BIRTHSEX, "valueCode": "F"}]}, base, membership)
    assert (synthea_like["gender_female"], synthea_like["initial_population"], synthea_like["numerator"]) == (True, False, True), "gender female without us-core-sex: not in the population; the Numerator definition (CMS124…:66-68) stands on its own"
    hpv = _code("CMS124", "hpv", membership, LOINC)
    young = gold.cms124(_patient("p1", "1998-05-01"), [_encounter("p1", "2026-03-02"), {"resourceType": "Observation", "status": "final", "code": _codings(*hpv), "effectiveDateTime": "2025-06-01T00:00:00Z", "valueString": "negative"}], membership)
    assert (young["initial_population"], young["hpv_within_5_years_age_30_plus"], young["numerator"]) == (True, False, False), "HPV counts from age 30 at the test"
    old = gold.cms124(_patient("p1", "1950-05-01"), base, membership)
    assert old["initial_population"] is False, "over 64 at the end of the period"


def test_cms124_an_unknown_age_keeps_the_hpv_criterion_unknown(membership):
    """A patient without a ``birthDate`` has an unknown age at the test: the age-30
    criterion is then unknown (None), never decided False through a zero (REV-D-004;
    the module promises three-valued logic and "never a zero")."""
    hpv = _code("CMS124", "hpv", membership, LOINC)
    observation = {"resourceType": "Observation", "status": "final", "code": _codings(*hpv), "effectiveDateTime": "2025-06-01T00:00:00Z", "valueString": "negative"}
    no_birth_date = gold.cms124(_patient("p1", None), [_encounter("p1", "2026-03-02"), observation], membership)
    assert no_birth_date["hpv_within_5_years_age_30_plus"] is None
    assert no_birth_date["numerator"] is None, "PAP is False and HPV unknown: the numerator is unknown"
    # The same observation on a patient whose age is known is decided, both ways.
    known_young = gold.cms124(_patient("p1", "1998-05-01"), [_encounter("p1", "2026-03-02"), observation], membership)
    known_old = gold.cms124(_patient("p1", "1980-05-01"), [_encounter("p1", "2026-03-02"), observation], membership)
    assert (known_young["hpv_within_5_years_age_30_plus"], known_old["hpv_within_5_years_age_30_plus"]) == (False, True)


def test_a_numerator_true_outside_the_population_is_flagged_listed_and_not_counted(membership):
    """Two layers, never blended: the flag is the definition's truth; the count is what scoring would report."""
    patient = _patient("p1", "1986-05-01", "male")
    bmi = _bmi("p1", "2026-03-02", 22.0)
    inside = gold.populations([patient, _encounter("p1", "2026-03-02"), bmi], ["p1"], gold.checkout_valuesets(REPO))["CMS69"]
    outside = gold.populations([patient, bmi], ["p1"], gold.checkout_valuesets(REPO))["CMS69"]
    assert inside["per_patient"][0]["initial_population"] and inside["per_patient"][0]["numerator"]
    assert outside["per_patient"][0]["initial_population"] is False and outside["per_patient"][0]["numerator"] is True
    assert outside["counts"] == {"initial_population": 0, "denominator": 0, "numerator": 1, "denominator_exclusions": None}
    assert outside["attributed_counts"]["numerator"] == 0 and outside["attributed_counts"]["initial_population"] == 0
    assert outside["attribution_differences"] == [{"patient_id": "p1", "population": "numerator", "flag": True, "attributed": False, "reason": "Numerator definition true outside the initial population"}]
    # inside the population the attributed numerator stays unknown while the exclusion flag is unknown (not derived)
    assert inside["attribution_differences"] == [] and inside["attributed_counts"]["numerator"] is None and "denominator_exclusions" in inside["attributed_count_reasons"]["numerator"]
    assert "MeasureEvaluator._population_masks" in outside["attribution_rule"] and outside["denominator_exception"]["count"] is None


def test_an_unknown_value_set_makes_the_population_null_not_zero():
    none = gold.Membership({oid: None for groups in gold.VALUESETS.values() for oids in groups.values() for oid in oids})
    adult = _patient("p1", "1986-05-01", "male")
    assert gold.cms69(adult, [_encounter("p1", "2026-03-02"), _bmi("p1", "2026-03-02", 22.0)], none)["initial_population"] is None
    assert gold.cms130(_patient("p1", "1976-05-01", "male"), [_encounter("p1", "2026-03-02")], none)["initial_population"] is None
    assert gold.cms130(adult, [_encounter("p1", "2026-03-02")], none)["initial_population"] is False, "a decided false leg (age) stays false whatever the unknown value set says"
    populations = gold.populations([adult, _encounter("p1", "2026-03-02"), _bmi("p1", "2026-03-02", 22.0)], ["p1"], {oid: None for groups in gold.VALUESETS.values() for oids in groups.values() for oid in oids})
    assert populations["CMS69"]["counts"]["initial_population"] is None and populations["CMS69"]["unknown"][0]["population"] == "initial_population"


def test_every_value_set_of_the_three_measures_has_an_expansion_here(membership):
    """A declared value set without an expansion would be a fact to record; on this checkout there is none."""
    missing = [oid for groups in gold.VALUESETS.values() for oids in groups.values() for oid in oids if membership.expansion(oid) is None]
    assert missing == []
    assert set(gold.MEASURES) == {"CMS125", "CMS50", "CMS69", "CMS130", "CMS124"}


def _cms50_resources(tasks_spec):
    """A patient with a qualifying office visit, two referrals (January and June 2026) and the given tasks.

    ``tasks_spec``: (based-on referral, status, executionPeriod end)."""
    patient = _patient("p1", "1980-05-01")
    encounter = {"resourceType": "Encounter", "id": "enc", "status": "finished", "class": {"code": "AMB"}, "type": [{"coding": [{"system": SNOMED, "code": "185349003"}]}], "subject": {"reference": "Patient/p1"}, "period": {"start": "2026-04-01T10:00:00Z", "end": "2026-04-01T11:00:00Z"}}
    referral_code = {"coding": [{"system": SNOMED, "code": "103696004"}]}
    early = {"resourceType": "ServiceRequest", "id": "ref-early", "status": "active", "intent": "order", "code": referral_code, "authoredOn": "2026-01-09T08:00:00Z", "subject": {"reference": "Patient/p1"}}
    late = {"resourceType": "ServiceRequest", "id": "ref-late", "status": "active", "intent": "order", "code": referral_code, "authoredOn": "2026-06-06T08:00:00Z", "subject": {"reference": "Patient/p1"}}
    tasks = [{"resourceType": "Task", "id": f"task-{index}", "status": status, "intent": "order", "code": {"coding": [{"system": LOINC, "code": "11488-4"}]}, "basedOn": [{"reference": f"ServiceRequest/{based_on}"}], "for": {"reference": "Patient/p1"}, "executionPeriod": {"start": "2026-01-10T08:00:00Z", "end": f"{end}T08:15:00Z"}} for index, (based_on, status, end) in enumerate(tasks_spec)]
    return [patient, encounter, early, late, *tasks]


def test_cms50_the_report_must_close_the_first_referral(membership):
    """CMS50FHIR…:111-137: the earliest referral is the one to close; the task must name it (basedOn), be
    completed, and end after that referral was authored and within the period."""
    assert membership.one([{"system": SNOMED, "code": "103696004"}], "CMS50", "referral") is True

    def run(*tasks_spec):
        resources = _cms50_resources(tasks_spec)
        patient = resources[0]
        return gold.cms50([r for r in resources if r is not patient], membership)

    none = run()
    assert (none["initial_population"], none["first_referral_id"], none["numerator"]) == (True, "ref-early", False), "a referral with no report closes nothing"
    closed = run(("ref-early", "completed", "2026-06-09"))
    assert (closed["first_referral_in_first_10_months"], closed["report_closing_referral"], closed["numerator"]) == (True, True, True)
    assert run(("ref-late", "completed", "2026-06-09"))["numerator"] is False, "a report on the later referral does not close the first one"
    assert run(("ref-early", "failed", "2026-06-09"))["numerator"] is False, "CMS50FHIR…:129: ConsultantReportObtained.status = 'completed' (a finished task is not enough)"
    assert run(("ref-early", "completed", "2026-01-09"))["numerator"] is False, ":128 executionPeriod ends AFTER FirstReferral.AuthorDate; ending on the authorship day is not after"
    assert run(("ref-early", "completed", "2026-12-31"))["numerator"] is True and run(("ref-early", "completed", "2027-01-01"))["numerator"] is False, ":130 ends during day of the Measurement Period"
    assert run(("ref-early", "completed", "2026-06-09"), ("ref-late", "completed", "2026-06-10"))["numerator"] is True


def test_cms50_official_cases_with_a_stale_subject_reference_are_still_scored_for_their_patient(membership):
    """Two CMS50 cases (2feec6c6…, 648157ed…) carry subject references to a patient that is not in the case, in the
    bundle the referee reads and in the loose files alike; the referee loads every resource of a case under the
    case's patient (fhir4ds/dqm/tests/conformance/database.py). Grouping the evidence by its reference drops it and
    answers False where the case says True. The other four cells the CMS50 cross-check once got wrong were a
    derivation defect (a `finished` task where the CQL says `completed`, no `basedOn` pairing): those cases name
    their patient correctly."""
    library, directory, _ = MEASURES["CMS50"]
    stale = []
    for case in sorted(p for p in (directory / library).iterdir() if p.is_dir()):
        resources, expected = _case(case)
        patient = next(r for r in resources if r["resourceType"] == "Patient")
        if any(crosswalk.patient_id_of(r) not in (None, patient["id"]) for r in resources):
            stale.append((case.name, resources, expected))
    assert [name[:8] for name, _, _ in stale] == ["2feec6c6", "648157ed"]
    for name, resources, expected in stale:
        mine = _derive("CMS50", resources, membership)
        assert expected == {"initial-population": 1, "denominator": 1, "numerator": 1}
        assert (mine["initial_population"], mine["numerator"]) == (True, True), name
        # grouping by the reference instead (what the cross-check did before) loses the case's evidence
        patient = next(r for r in resources if r["resourceType"] == "Patient")
        by_reference = [r for r in resources if crosswalk.patient_id_of(r) == patient["id"]]
        assert gold.MEASURES["CMS50"]["derive"](patient, by_reference, membership)["initial_population"] is False
