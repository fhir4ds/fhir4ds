"""AMUX-322: population SQL must not depend on a metadata-preparation ritual.

``CQLToSQLTranslator.prepare_population_metadata`` lowers every definition once so
that ``context.definition_meta`` is complete before the population SQL is built.
Only the DQM conformance runner and the workload replay call it. Every other caller
of ``translate_library_to_population_sql`` - the public ``fhir4ds.evaluate_measure``
first of all - builds the same SQL with the metadata of FORWARD-REFERENCED definitions
still missing, and ``_classify_definition_ref`` then falls back to a default shape.
On CMS50 that turned ``Initial Population`` / ``Denominator`` to ``True`` for 6 of 33
patients where the fixtures say ``False``.

These tests call the translator the way a user does and compare with the fixtures.
They need the QI-Core 2025 fixture submodule and are skipped without it.
"""

from __future__ import annotations

import contextlib
import io
from pathlib import Path

import pytest

import fhir4ds
from fhir4ds.cql.parser import parse_cql
from fhir4ds.cql.translator import CQLToSQLTranslator

REPO_ROOT = Path(__file__).resolve().parents[4]
CQL_DIR = REPO_ROOT / "tests" / "data" / "ecqm-content-qicore-2025" / "input" / "cql"

pytestmark = [pytest.mark.integration]

MEASURES = ("CMS50", "CMS125")


def _measure(measure_id: str):
    from fhir4ds.dqm.tests.conformance.cli import _discover_measures

    with contextlib.redirect_stdout(io.StringIO()):
        found = [c for c in _discover_measures("qi-core-2025") if c.id == measure_id]
    assert len(found) == 1, f"{measure_id} is not in the qi-core-2025 suite"
    return found[0]


def _loader(measure_config):
    def library_loader(alias: str, version=None):
        for path in measure_config.include_paths:
            lib_file = path / f"{alias}.cql"
            if lib_file.exists():
                return parse_cql(lib_file.read_text())
        return None

    return library_loader


@pytest.fixture(scope="module")
def loaded():
    """``{measure id: (suite, connection, measure config)}`` with every test patient loaded."""
    if not (CQL_DIR / "CMS50FHIRCRLReceiptofSpecialistReport.cql").exists():
        pytest.skip("QI-Core 2025 fixture submodule (tests/data/ecqm-content-qicore-2025) is not checked out")
    from fhir4ds.dqm.tests.conformance.database import BenchmarkDatabase
    from fhir4ds.dqm.tests.conformance.loader import load_test_suite

    configs = [_measure(m) for m in MEASURES]
    db = BenchmarkDatabase()
    with contextlib.redirect_stdout(io.StringIO()):
        db.load_all_test_data(configs)
        db.load_all_valuesets([p for c in configs for p in c.valueset_paths])
    yield {c.id: (load_test_suite(c), db.conn, c) for c in configs}
    db.conn.close()


def _normalise(value) -> str:
    """A population flag is a Boolean; SQL NULL is ``False`` for membership and numpy
    Booleans are compared by value."""
    if value is None:
        return "False"
    if hasattr(value, "size") and value.size == 1:
        value = value.item()
    if isinstance(value, bool):
        return str(value)
    if hasattr(value, "tolist"):
        return repr(value.tolist())
    return repr(value)


def _public_flags(measure_config, conn, suite) -> dict[str, dict[str, str]]:
    """``fhir4ds.evaluate_measure`` as a user calls it: one row per patient."""
    frame = fhir4ds.evaluate_measure(
        str(measure_config.cql_path),
        conn,
        output_columns=None,
        parameters={"Measurement Period": suite.measurement_period},
        include_paths=[str(p) for p in measure_config.include_paths],
    )
    return {
        str(row["patient_id"]): {k: _normalise(v) for k, v in row.items() if k != "patient_id"}
        for row in frame.to_dict("records")
    }


@pytest.mark.parametrize("measure_id", MEASURES)
def test_public_evaluate_measure_matches_the_fixtures(loaded, measure_id):
    suite, conn, measure_config = loaded[measure_id]
    got = _public_flags(measure_config, conn, suite)
    wrong: list[str] = []
    # The database holds every measure's patients; only this measure's are judged.
    for case in suite.test_cases:
        row = got[case.patient_id]
        for definition, expected in case.expected_results.items():
            if definition in row and row[definition] != str(bool(expected)):
                wrong.append(f"{case.patient_id}: {definition} public={row[definition]} fixture={expected}")
    assert not wrong, "fhir4ds.evaluate_measure disagrees with the fixtures:\n" + "\n".join(wrong)


@pytest.mark.parametrize("measure_id", MEASURES)
def test_public_evaluate_measure_equals_the_harness_shape(loaded, measure_id):
    """The route the conformance runner takes must not be the only correct one."""
    suite, conn, measure_config = loaded[measure_id]
    library = parse_cql(measure_config.cql_path.read_text())
    definitions = [
        s.name for s in library.statements
        if type(s).__name__ == "Definition" and not s.name.startswith("SDE")
    ]
    harness = CQLToSQLTranslator(
        connection=conn, library_loader=_loader(measure_config), audit_mode=False, strict_profiles=True,
    )
    harness.prepare_population_metadata(library)
    sql = harness.translate_library_to_population_sql(
        library=library, output_columns={n: n for n in definitions},
        parameters={"Measurement Period": suite.measurement_period},
    )
    expected = {
        str(r["patient_id"]): {c: _normalise(r[c]) for c in definitions}
        for r in conn.execute(sql).df().to_dict("records")
    }
    got = _public_flags(measure_config, conn, suite)
    patients = [case.patient_id for case in suite.test_cases]
    # Only this measure's own patients: the database holds every measure's.
    expected = {p: expected[p] for p in patients}
    got = {p: got[p] for p in patients}
    assert set(got) == set(expected), "the two routes return different patients"
    differing = {
        patient: {c: (got[patient][c], expected[patient][c]) for c in definitions
                  if got[patient][c] != expected[patient][c]}
        for patient in expected
    }
    differing = {p: d for p, d in differing.items() if d}
    assert not differing, "public route != harness route:\n" + "\n".join(f"{p}: {d}" for p, d in differing.items())


@pytest.mark.parametrize("measure_id", MEASURES)
def test_population_sql_is_the_same_with_or_without_the_preparation_step(loaded, measure_id):
    """The method builds one SQL for a library; no caller can get another by skipping
    a step (AMUX-322 option A)."""
    suite, conn, measure_config = loaded[measure_id]
    library = parse_cql(measure_config.cql_path.read_text())
    definitions = [s.name for s in library.statements if type(s).__name__ == "Definition"]
    columns = {n: n for n in definitions}
    parameters = {"Measurement Period": suite.measurement_period}

    prepared = CQLToSQLTranslator(
        connection=conn, library_loader=_loader(measure_config), audit_mode=False, strict_profiles=True,
    )
    prepared.prepare_population_metadata(library)
    with_preparation = prepared.translate_library_to_population_sql(
        library=library, output_columns=columns, parameters=parameters,
    )

    plain = CQLToSQLTranslator(
        connection=conn, library_loader=_loader(measure_config), audit_mode=False, strict_profiles=True,
    )
    without_preparation = plain.translate_library_to_population_sql(
        library=library, output_columns=columns, parameters=parameters,
    )
    assert without_preparation == with_preparation


def test_dqm_measure_evaluator_tests_a_forward_referenced_resource_define(tmp_path):
    """``dqm.MeasureEvaluator`` calls the same method without the preparation step.

    This is a control: on this measure the evaluator is correct with and without the
    fix (measured 2026-12-20), so the test pins that it stays so. The population is
    ``"Later" is not null`` where ``"Later"`` (the female patients, a resource list)
    is defined after it; the male patient must not be in the population.
    """
    import duckdb

    from fhir4ds.dqm import MeasureEvaluator
    from fhir4ds.cql import FHIRDataLoader

    con = duckdb.connect(":memory:")
    try:
        fhir4ds.register(con)
        loader = FHIRDataLoader(con)
        loader.load_resource({"resourceType": "Patient", "id": "p-male", "gender": "male"})
        loader.load_resource({"resourceType": "Patient", "id": "p-female", "gender": "female"})
        measure = {
            "resourceType": "Measure",
            "id": "forward-reference",
            "library": ["http://example.com/Library/ForwardReference"],
            "group": [{
                "population": [{
                    "code": {"coding": [{"code": "initial-population"}]},
                    "criteria": {"language": "text/cql-identifier", "expression": "Initial Population"},
                }],
            }],
            "scoring": {"coding": [{"code": "proportion"}]},
        }
        cql = (
            "library ForwardReference version '1.0.000'\n"
            "using FHIR version '4.0.1'\n"
            "context Patient\n"
            "define \"Initial Population\":\n"
            "    \"Later\" is not null\n"
            "define \"Later\":\n"
            "    [Patient] P where P.gender = 'female'\n"
        )
        cql_path = tmp_path / "ForwardReference.cql"
        cql_path.write_text(cql)
        frame = MeasureEvaluator(con).evaluate(
            measure_bundle=measure, cql_library_path=str(cql_path),
        ).dataframe
    finally:
        con.close()
    flags = dict(zip(frame["patient_id"].astype(str), frame["initial_population"].astype(str)))
    assert flags == {"p-female": "True", "p-male": "False"}


def test_a_translator_reused_for_another_library_prepares_again(loaded):
    """The prepared state belongs to one library, not to the translator.

    A translator that translated library A (``"L"`` is a resource list) and is
    then asked for library B, which defines the SAME names with ``"L"`` a Boolean,
    must classify B's reference from B's metadata, not from A's stale entry: the
    SQL must equal a fresh translator's.
    """
    _suite, conn, _config = loaded["CMS50"]
    header = "library T version '1'\nusing FHIR version '4.0.1'\ncontext Patient\n"
    first = header + (
        'define "IP": "L" is not null\n'
        'define "L": [Patient] P where P.gender = \'female\'\n'
    )
    second = header + 'define "IP": "L"\ndefine "L": true\n'
    kwargs = dict(output_columns={"ip": "IP"}, parameters={}, patient_ids=None)
    reused = CQLToSQLTranslator(connection=conn, audit_mode=False)
    reused.translate_library_to_population_sql(library=parse_cql(first), **kwargs)
    fresh = CQLToSQLTranslator(connection=conn, audit_mode=False)
    assert (
        reused.translate_library_to_population_sql(library=parse_cql(second), **kwargs)
        == fresh.translate_library_to_population_sql(library=parse_cql(second), **kwargs)
    )
