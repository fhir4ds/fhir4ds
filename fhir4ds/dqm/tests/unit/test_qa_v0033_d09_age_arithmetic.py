"""v0.0.33 Domain 9 — arithmetic on an age result (QA-D09-001).

``AgeInYearsAt(…) - <Decimal expression>`` was NULL for every patient with no
warning (as a stratifier: one ``unknown`` stratum) and the named form raised a
binder error. Integer ⊕ Decimal promotes to Decimal (CQL 1.5 §6 Arithmetic
header), and an age is a scalar-or-uncertainty value: the arithmetic is the
uncertainty-aware one for the inline AND the named form.
"""

import pytest

import fhir4ds
from fhir4ds.cql.loader import FHIRDataLoader
from fhir4ds.dqm import MeasureEvaluator
from fhir4ds.dqm.evaluator import _audit_cell_is_true

LIBRARY = "http://example.org/Library/QaD09Age"

CQL = f"""library QaD09Age version '1.0.0'
using FHIR version '4.0.1'
parameter "Measurement Period" Interval<DateTime>
  default Interval[@2026-01-01T00:00:00.000, @2026-12-31T23:59:59.999]
context Patient
define "Age Named": AgeInYearsAt(start of "Measurement Period")
// born 1980: 46 at 2026 -> 36, 41 and 41.0
define "Minus Int": AgeInYearsAt(start of "Measurement Period") - 10
define "Minus Dec": AgeInYearsAt(start of "Measurement Period") - 5.0
define "Minus Named": "Age Named" - 5.0
define "Minus Expr": AgeInYearsAt(start of "Measurement Period") - (10 / 2)
define "Minus Implicit": Patient.ageInYearsAt(start of "Measurement Period") - 5.0
define "IPP": Patient.id is not null
define "Obs Int": "Minus Int" > 35
define "Obs Dec": "Minus Dec" = 41
define "Obs Named": "Minus Named" = 41
define "Obs Expr": "Minus Expr" = 41
define "Obs Implicit": "Minus Implicit" = 41
"""

MEASURE = {
    "resourceType": "Measure", "id": "qa-d09-age", "status": "active",
    "library": [LIBRARY],
    "scoring": {"coding": [{"code": "continuous-variable"}]},
    "group": [{"id": "g1", "population": [
        {"code": {"coding": [{"code": "measure-population"}]},
         "criteria": {"expression": "IPP"}, "id": "ipp"},
        {"code": {"coding": [{"code": "measure-observation"}]},
         "criteria": {"name": "Obs Int", "expression": "Obs Int"}, "id": "obs-int"},
        {"code": {"coding": [{"code": "measure-observation"}]},
         "criteria": {"name": "Obs Dec", "expression": "Obs Dec"}, "id": "obs-dec"},
        {"code": {"coding": [{"code": "measure-observation"}]},
         "criteria": {"name": "Obs Named", "expression": "Obs Named"}, "id": "obs-named"},
        {"code": {"coding": [{"code": "measure-observation"}]},
         "criteria": {"name": "Obs Expr", "expression": "Obs Expr"}, "id": "obs-expr"},
        {"code": {"coding": [{"code": "measure-observation"}]},
         "criteria": {"name": "Obs Implicit", "expression": "Obs Implicit"}, "id": "obs-implicit"},
    ]}],
}

# The Decimal operand is answered by the Python engine now (R2, QA-D09-001:
# `_uncertain_operand` in `udf/datetime.py`). The native half
# (`cql::uncertain_number_parse`) is in the tree but the bundled cql binaries
# predate it, so the desktop surface is a strict claim that flips on the
# rebuild; `python_only` must pass today.
SURFACES = ["desktop", "python_only"]


@pytest.fixture(scope="module", params=SURFACES)
def evaluated(request, tmp_path_factory):
    path = tmp_path_factory.mktemp("qa-d09-age") / "QaD09Age.cql"
    path.write_text(CQL)
    if request.param == "python_only":
        import duckdb

        from fhir4ds.cql.duckdb.extension import _register_python_supplements

        con = duckdb.connect(config={"allow_unsigned_extensions": True})
        _register_python_supplements(con, cpp_loaded=False, include_fhirpath=True)
    else:
        con = fhir4ds.create_connection()
        fhir4ds.register(con)
    FHIRDataLoader(con).load_resource(
        {"resourceType": "Patient", "id": "p1", "gender": "female", "birthDate": "1980-01-01"})
    evaluator = MeasureEvaluator(con)
    result = evaluator.evaluate(
        measure_bundle=MEASURE, cql_library_path=path,
        parameters={"Measurement Period": ("2026-01-01", "2026-12-31")},
    )
    return request.param, evaluator, result


def _truth(result, column: str) -> list[bool]:
    return [_audit_cell_is_true(cell) for cell in result.dataframe[column]]


def test_integer_operand_on_an_age_is_uncertainty_aware(evaluated):
    _, _, result = evaluated
    # the first measure-observation column is the Integer one
    first = [c for c in result.dataframe.columns if c.startswith("measure_observation")]
    assert _truth(result, first[0]) == [True]


@pytest.mark.parametrize("index", [1, 2, 3, 4], ids=["inline-decimal", "named", "expression", "implicit"])
def test_decimal_operand_on_an_age_is_uncertainty_aware(evaluated, index):
    surface, _, result = evaluated
    first = [c for c in result.dataframe.columns if c.startswith("measure_observation")]
    truth = _truth(result, first[index])
    if surface == "desktop" and truth != [True]:
        pytest.xfail("engine: the bundled cql bundle parses integers only (QA-D09-001, pending rebuild)")
    assert truth == [True]
