"""A point→interval promotion must be PROVABLE, or it fabricates bounds.

QA-D03-005 taught ``overlaps`` / ``meets`` / ``meets before`` /
``meets after`` / ``overlaps before`` / ``overlaps after`` / ``except`` /
``intersect`` to promote a POINT peer to the degenerate interval
``[point, point]`` — the reference engine's rule, anchored by the official
fixtures ``IntegerIntervalAfterPointTrue`` / ``IntegerIntervalPointAfterTrue``.

The first version of that rule asked the question the other way round: it
promoted unless the operand was *provably something else* (a list, an interval
AST node, a row collection, null).  A value whose CQL type merely could not be
resolved was therefore promoted — and fabricating bounds around a value that
is really an INTERVAL is silent corruption, not a Binder Error.

CMS136 (us-core 2025) is what that cost.  Its group-2 definitions rest on

    define "ADHD Medications Taken on IPSD or During Continuation and
            Maintenance Phase":
      ... ) ) ADHDMedication
        let IPSDAndContinuationMaintenancePhase: Interval["IPSD", "IPSD" + 300 days]
        return all ADHDMedication
          intersect IPSDAndContinuationMaintenancePhase

where ``ADHDMedication`` is a query alias bound per ELEMENT of
``List<Interval<Date>>`` (``rolloutIntervals()``).  A query alias is not a
define, so ``_static_structural_type_name`` has no entry for it: the whole
interval became ``intervalFromBounds(CAST(CAST(_lt_ADHDMedication AS VARCHAR)
AS VARCHAR), <same>, TRUE, TRUE)``, the intersection with the phase interval
answered NULL, and 25 of 64 patients lost ``Initial Population 2`` /
``Denominator 2`` / ``Numerator 2`` / ``Denominator Exclusion 2`` — 72 cells,
all one direction, all silent (60.9% instead of 64/64).

The rule is now positive: promote only on evidence (a statically known CQL
point type — Integer, Long, Decimal, Quantity, Date, DateTime, Time).  An
unprovable peer keeps its pre-QA-D03-005 shape, so the worst outcome is the
Binder Error it used to be.

The two load-bearing patients restored here are the ones earlier fixes made
correct for their own reasons: ``fcd9a2f3`` (two encounters on the same day,
``return`` de-duplicates, so ``Count >= 2`` is false) and ``a46db6aa`` (two
atomoxetine requests, 209-day and 1-day supply, both must count against the
phase interval).  Both are inside the failing 25, so a fix that merely moves
the number has to move these cells for the right reason too.
"""

import os

import pytest

QI_CORE_SUITE = os.path.join(
    os.path.dirname(__file__), "..", "..", "..", "..", "tests", "data",
    "ecqm-content-qicore-2025",
)
US_CORE_SUITE = os.path.join(
    os.path.dirname(__file__), "..", "..", "..", "..", "tests", "data",
    "dqm-content-cms-2025",
)

#: ``intervalFromBounds(CAST(CAST(<value> AS VARCHAR) AS VARCHAR), ...)`` is the
#: degenerate-interval wrap: a point promoted to ``[point, point]``.  A LITERAL
#: point is promoted the same way but starts from its own SQL text, so the
#: CAST-of-CAST shape is specific to a value the translator decided to promote
#: without knowing what it was.
DEGENERATE_WRAP = "intervalFromBounds(CAST(CAST("

#: Patients whose group-2 cells the regression took away, by what they pin.
GROUP_TWO_PATIENTS = {
    # a plain group-2 patient: nothing but the collapse made these false
    "0039c514-9277-46cd-9e6a-2f402b5357f5": {
        "Initial Population 2": True,
        "Denominator 2": True,
        "Numerator 2": True,
    },
    # the return-distinct patient: two encounters, same day → Numerator false
    "fcd9a2f3-49f1-41e4-9112-3a62b1455b06": {
        "Initial Population 2": True,
        "Denominator 2": True,
        "Numerator 2": False,
    },
    # the two-request patient: 209-day and 1-day supply, both must count
    "a46db6aa-5016-4111-bc4e-a31156c87ec6": {
        "Initial Population 2": True,
        "Denominator 2": True,
        "Numerator 2": False,
    },
}


def _measure_config(measure_id: str, suite: str = "us-core-2025"):
    from fhir4ds.dqm.tests.conformance import cli as dqm_cli

    for cfg in dqm_cli._discover_measures(suite):
        if cfg.id == measure_id:
            return cfg
    return None


@pytest.fixture(scope="module")
def cms136_medication_definition_sql():
    """The group-2 medication definition, translated (no execution).

    This is the definition the populations rest on, so its shape decides them.
    """
    if not os.path.isdir(US_CORE_SUITE):
        pytest.skip(f"us-core content package not present at {US_CORE_SUITE}")
    cfg = _measure_config("CMS136", "us-core-2025")
    if cfg is None:
        pytest.skip("CMS136 is not present in the discovered us-core suite")

    from fhir4ds.cql.parser import parse_cql
    from fhir4ds.cql.translator.translator import CQLToSQLTranslator

    library = parse_cql(cfg.cql_path.read_text())

    def library_loader(alias: str, version=None):
        for path in cfg.include_paths:
            lib_file = path / f"{alias}.cql"
            if lib_file.exists():
                return parse_cql(lib_file.read_text())
        return None

    translator = CQLToSQLTranslator(library_loader=library_loader)
    definitions = translator.translate_library(library)
    definition = definitions[
        "ADHD Medications Taken on IPSD or During Continuation and "
        "Maintenance Phase"
    ]
    return definition.to_sql() if hasattr(definition, "to_sql") else str(definition)


@pytest.fixture(scope="module")
def cms136_result():
    """Translate + execute CMS136 once; both assertions read this run."""
    if not os.path.isdir(US_CORE_SUITE):
        pytest.skip(f"us-core content package not present at {US_CORE_SUITE}")
    cfg = _measure_config("CMS136", "us-core-2025")
    if cfg is None:
        pytest.skip("CMS136 is not present in the discovered us-core suite")

    from fhir4ds.dqm.tests.conformance import database
    from fhir4ds.dqm.tests.conformance.loader import load_test_suite
    from fhir4ds.dqm.tests.conformance.runner import run_measure

    db = database.BenchmarkDatabase()
    try:
        db.load_all_test_data([cfg])
        db.load_all_valuesets(
            sorted({str(p): p for p in cfg.valueset_paths}.values(), key=str)
        )
        result = run_measure(
            db.conn,
            cfg,
            load_test_suite(cfg),
            all_columns=False,
            audit=False,
        )
    finally:
        db.conn.close()
    assert result.results, "CMS136 produced no per-patient rows"
    return result


@pytest.mark.slow
@pytest.mark.integration
def test_cms136_never_fabricates_a_degenerate_interval(
    cms136_medication_definition_sql,
):
    """The medication-record interval must reach ``intervalIntersect`` intact."""
    sql = cms136_medication_definition_sql
    # Booleans first: a 1.2 MB definition string makes pytest's own assertion
    # diff (-notin_text) build a multi-megabyte message.
    promoted = DEGENERATE_WRAP in sql
    assert not promoted, (
        "a query alias bound per element of List<Interval<Date>> was wrapped as "
        "the degenerate interval [alias, alias]; the intersect with the phase "
        f"interval then answers NULL for every patient (offset {sql.find(DEGENERATE_WRAP)})"
    )
    # The check above must not be satisfiable by dropping the intersection
    # altogether: the definition still intersects the phase.
    assert "intervalIntersect" in sql


@pytest.mark.slow
@pytest.mark.integration
def test_cms136_group_two_populations_are_restored(cms136_result):
    """Every group-2 population column, and the two load-bearing patients."""
    assert cms136_result.comparison is not None
    assert cms136_result.comparison.mismatched_patients == []
    assert cms136_result.comparison.accuracy_pct == 100.0

    rows = {row["patient_id"]: row for row in cms136_result.results}
    for patient_id, expected in GROUP_TWO_PATIENTS.items():
        row = rows.get(patient_id)
        assert row is not None, f"{patient_id} is not in the CMS136 results"
        for column, value in expected.items():
            assert row[column] is value, (
                f"{patient_id}.{column} = {row[column]!r}, expected {value!r}"
            )
