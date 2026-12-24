"""Independent expected population flags for an official eCQM test case (RT-D).

Nothing here reads the engine's output. The expected flags of a case are read
from its own ``MeasureReport-<id>.json``: a population is true when the report
gives it a ``count`` of 1 or more. The population-code to definition-name
table is written out here on purpose, with a test, instead of being borrowed
from the conformance runner: a reader that is independent of the engine must
also be independent of the runner's own name handling.
"""

from __future__ import annotations

import json
from pathlib import Path

# MeasureReport population code -> the definition name used in results tables.
POPULATION_NAMES = {
    "initial-population": "Initial Population",
    "denominator": "Denominator",
    "denominator-exclusion": "Denominator Exclusions",
    "denominator-exception": "Denominator Exceptions",
    "numerator": "Numerator",
    "numerator-exclusion": "Numerator Exclusions",
    "measure-observation": "Measure Observations",
}


class ExpectedReportError(ValueError):
    """A MeasureReport that cannot be read as one patient's expected flags."""


def flags_from_measure_report(report: dict) -> dict[str, bool]:
    """Expected population flags of one ``MeasureReport`` resource."""
    if report.get("resourceType") != "MeasureReport":
        raise ExpectedReportError(f"not a MeasureReport: {report.get('resourceType')!r}")
    groups = report.get("group", [])
    if len(groups) != 1:
        raise ExpectedReportError(f"expected exactly one group, found {len(groups)}")
    flags: dict[str, bool] = {}
    for population in groups[0].get("population", []):
        codings = population.get("code", {}).get("coding", [])
        code = codings[0].get("code", "") if codings else ""
        if code not in POPULATION_NAMES:
            raise ExpectedReportError(f"unmapped population code {code!r}; add it to POPULATION_NAMES")
        name = POPULATION_NAMES[code]
        if name in flags:
            raise ExpectedReportError(f"population {code!r} is listed twice; the expected flag would be ambiguous")
        count = population.get("count")
        if type(count) is not int or count < 0:
            raise ExpectedReportError(f"population {code!r} has no non-negative integer count: {count!r}")
        flags[name] = count >= 1
    return flags


def patient_id_of_case(report: dict, case_dir: Path) -> str:
    """The patient a case report belongs to.

    A report's ``subject`` reference is used when it has one. These case
    reports carry none (the file is named after the REPORT's id), so the
    patient is the one ``Patient-<id>.json`` in the same case directory. A
    case with no patient, or more than one, is an error.
    """
    subject = report.get("subject", {}).get("reference")
    if subject:
        prefix, _, patient_id = subject.rpartition("/")
        if prefix == "Patient" and patient_id:
            return patient_id
    patients = sorted(case_dir.glob("Patient-*.json"))
    if len(patients) != 1:
        raise ExpectedReportError(f"{case_dir.name}: expected one Patient file, found {len(patients)}")
    return patients[0].stem[len("Patient-"):]


def expected_flags_for_measure(measure_dir: Path) -> dict[str, dict[str, bool]]:
    """``{patient_id: {definition: expected}}`` from every case's report file."""
    result: dict[str, dict[str, bool]] = {}
    reports = sorted(measure_dir.glob("*/MeasureReport-*.json"))
    if not reports:
        raise ExpectedReportError(f"no MeasureReport files under {measure_dir}")
    for path in reports:
        report = json.loads(path.read_text(encoding="utf-8"))
        patient_id = patient_id_of_case(report, path.parent)
        if patient_id in result:
            raise ExpectedReportError(f"two reports for patient {patient_id}")
        result[patient_id] = flags_from_measure_report(report)
    return result
