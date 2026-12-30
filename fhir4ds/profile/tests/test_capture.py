"""The capture session on the QI-Core 2025 fixture database through the harness
loader (plan section 8, "Capture"), plus the INV-2 and INV-3 checks on a
trivial and a failing statement. Skipped when the fixture submodule is absent."""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import typing as _t
from pathlib import Path

import duckdb
import pytest

from fhir4ds.dqm.tests.conformance.content_digest import measure_content
from fhir4ds.dqm.tests.conformance.database import BenchmarkDatabase
from fhir4ds.dqm.tests.conformance.loader import load_test_suite
from fhir4ds.dqm.tests.conformance.runner import _translate_measure
from fhir4ds.profile import backends as backends_module
from fhir4ds.profile.capture import (
    PROFILE_PREFIX,
    RECORDED_SETTINGS,
    CaptureInputError,
    _Capture,
    capture_profile,
)
from fhir4ds.profile.operators import SHAPE_15, SHAPE_20
from fhir4ds.profile.schema import (
    LIMITATIONS,
    MEASURED,
    UNAVAILABLE,
    Inputs,
    PatientScopedSize,
    Profile,
    ProfileSchemaError,
)
from fhir4ds.workload.identity import WorkloadIdentity

from .test_schema import assert_every_number_is_labelled

FIXTURE = Path(__file__).resolve().parents[3] / "tests" / "data" / "ecqm-content-qicore-2025"
pytestmark = pytest.mark.skipif(not FIXTURE.is_dir(), reason="tests/data/ecqm-content-qicore-2025 is absent")

LIGHT, HEAVY = ("CMS50", "CMS125"), "CMS0334"
TRIVIAL_CQL = """library T version '1'
using FHIR
context Patient
define "IP": Patient.gender = 'female'
"""


# -- harness inputs -----------------------------------------------------------------


def _measure_config(measure_id: str):
    from fhir4ds.dqm.tests.conformance.cli import _discover_measures

    return next(c for c in _discover_measures("qi-core-2025") if c.id == measure_id)


def _inputs(measure_id: str) -> dict[str, _t.Any]:
    from fhir4ds.cql.parser import parse_cql
    from fhir4ds.cql.parser.ast_nodes import Definition

    config = _measure_config(measure_id)
    text = config.cql_path.read_text()
    library = parse_cql(text)
    populations = {
        statement.name: statement.name
        for statement in library.statements
        if isinstance(statement, Definition) and not statement.name.startswith("SDE")
    }
    suite = load_test_suite(config)
    parameters = {"Measurement Period": suite.measurement_period} if suite.measurement_period else None

    def loader(alias: str, version: str | None = None) -> str | None:
        for path in config.include_paths:
            if (path / f"{alias}.cql").exists():
                return (path / f"{alias}.cql").read_text()
        return None

    identity = WorkloadIdentity(
        measure_id,
        "qi-core-2025",
        hashlib.sha256(text.encode()).hexdigest(),
        {"kind": "named", "name": "qi-core-2025 fixture"},
        (),
        {label: (name,) for label, name in populations.items()},
        parameters,
    )
    return {
        "identity": identity,
        "cql_text": text,
        "library_loader": loader,
        "populations": populations,
        "parameters": parameters,
        "patient_ids": [case.patient_id for case in suite.test_cases],
        "config": config,
    }


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Every statement the capture sends (INV-2): all of them go through
    ``capture._execute``, the one place the module routes SQL through."""
    from fhir4ds.profile import capture as capture_module

    statements: list[str] = []
    real = capture_module._execute

    def recording(connection, sql, parameters=None):  # noqa: ANN001 - DuckDB's signature
        statements.append(sql)
        return real(connection, sql) if parameters is None else real(connection, sql, parameters)

    monkeypatch.setattr(capture_module, "_execute", recording)
    return statements


@pytest.fixture(scope="module")
def database() -> _t.Iterator[BenchmarkDatabase]:
    from fhir4ds.dqm.tests.conformance.cli import _discover_measures

    configs = [c for c in _discover_measures("qi-core-2025") if c.id in (*LIGHT, HEAVY)]
    db = BenchmarkDatabase()
    db.load_all_test_data(configs)
    db.load_all_valuesets([p for c in configs for p in c.valueset_paths])
    yield db
    db.conn.close()


def _capture(db: BenchmarkDatabase, measure_id: str, **kwargs: _t.Any) -> Profile:
    db.scope_to_measure(measure_id)
    inputs = _inputs(measure_id)
    inputs.pop("config")
    return capture_profile(db.conn, **{**inputs, **kwargs})


# -- the fixture measures ------------------------------------------------------------


@pytest.mark.parametrize("measure_id", [*LIGHT, HEAVY])
def test_stages_are_present_and_positive(database: BenchmarkDatabase, measure_id: str) -> None:
    profile = _capture(database, measure_id, repeats=2)
    assert profile.error is None
    stages = profile.stages
    for name in ("parse_ms", "prepare_metadata_ms", "generate_sql_ms", "translate_ms", "plan_ms", "profile_run_ms", "latency_ms"):
        metric = getattr(stages, name)
        assert metric.status == MEASURED and metric.value > 0, name
    assert len(stages.execute_ms.samples) == 2
    assert stages.execute_ms.min.value <= stages.execute_ms.median.value <= stages.execute_ms.max.value
    assert stages.execute_ms.first_run_ms.status == MEASURED
    assert stages.translate_ms.value == pytest.approx(stages.prepare_metadata_ms.value + stages.generate_sql_ms.value)
    assert stages.noise_band_ms.status == MEASURED and stages.noise_band_ms.value >= 20
    assert profile.operators.node_count.value > 0
    assert profile.operators.shape in (SHAPE_15, SHAPE_20)
    assert_every_number_is_labelled(profile)


def test_the_statement_is_the_harness_statement_and_runs_unchanged(
    database: BenchmarkDatabase, sent: list[str]
) -> None:
    """INV-1 and INV-2: same SQL as the harness; executed as is behind the two prefixes."""
    profile = _capture(database, "CMS50", repeats=2)
    inputs = _inputs("CMS50")
    from fhir4ds.cql.parser import parse_cql

    harness_sql, _, _ = _translate_measure(
        database.conn,
        parse_cql(inputs["cql_text"]),
        inputs["config"],
        inputs["populations"],
        inputs["parameters"],
        inputs["patient_ids"],
        False,
    )
    assert profile.sql == harness_sql
    assert sent.count(profile.sql) == 3  # warm-up + two timed executions
    assert sent.count(profile.identity.run.execution_prefixes["plan"] + profile.sql) == 1
    assert sent.count(PROFILE_PREFIX + profile.sql) == 1
    # No third shape of the statement is ever sent.
    assert not [s for s in sent if profile.sql in s and s not in (profile.sql, profile.identity.run.execution_prefixes["plan"] + profile.sql, PROFILE_PREFIX + profile.sql)]
    # The translator's own statement carries the patient scope in its ``_patients`` CTE and is
    # executed unchanged (INV-2). Every OTHER statement the capture sends (its count queries)
    # binds patient ids as parameters: an id never appears as SQL text outside the statement.
    statement_forms = (profile.sql, profile.identity.run.execution_prefixes["plan"] + profile.sql, PROFILE_PREFIX + profile.sql)
    assert not [s for s in sent if _inputs("CMS50")["patient_ids"][0] in s and s not in statement_forms]
    assert [s for s in sent if "?" in s and s not in statement_forms], "no parameterised statement was sent"


def test_results_equal_a_plain_execution(database: BenchmarkDatabase) -> None:
    profile = _capture(database, "CMS50", repeats=2)
    cursor = database.conn.execute(profile.sql)
    columns = [column[0] for column in cursor.description]
    rows = cursor.fetchall()
    assert profile.results.columns == columns
    # The artifact stores every cell as JSON text (plan 5.3); a SQL NULL is the text ``null``.
    plain = [[json.dumps(cell) for cell in row] for row in rows]
    assert profile.results.rows == plain
    assert profile.results.content["patients"] == len(_inputs("CMS50")["patient_ids"])


def test_the_digest_equals_the_harness_digest(database: BenchmarkDatabase) -> None:
    """AC2: the digest equals what the conformance harness computes from its DataFrame rows."""
    pytest.importorskip("pandas", reason="the harness builds its rows through pandas")
    profile = _capture(database, "CMS50", repeats=2)
    harness = measure_content(database.conn.execute(profile.sql).df().to_dict("records"))
    assert profile.results.content == harness


def test_inputs_memory_and_backends_are_labelled(database: BenchmarkDatabase) -> None:
    profile = _capture(database, "CMS50", repeats=1)
    tables = {row.name: row.rows for row in profile.inputs.tables}
    assert list(tables) == ["resources"] and tables["resources"].status == MEASURED
    scoped = {(row.resource_type, row.patients.value) for row in profile.inputs.patient_scoped}
    assert ("Patient", 33) in scoped
    assert all(row.rows.status == MEASURED and row.table == "resources" for row in profile.inputs.patient_scoped)
    assert profile.inputs.eligible_rows.status == UNAVAILABLE
    assert profile.inputs.rows_scanned_engine.status == MEASURED
    assert profile.memory.process_hwm_scope == "process"
    assert profile.memory.process_hwm_bytes.status == MEASURED
    for name in ("peak_buffer_bytes", "total_allocated_bytes"):
        assert getattr(profile.memory.query, name).status == MEASURED
    assert profile.memory.duckdb_memory_after.tags
    backends = {row.name: row for row in profile.function_backends}
    assert backends and all(row.occurrences_in_plan.status == MEASURED for row in backends.values())
    assert "fhirpath_text" in backends and backends["fhirpath_text"].backend in backends_module.BACKENDS
    assert profile.identity.engine.mode == "native"
    assert profile.identity.engine.native.fhirpath_cpp and profile.identity.engine.native.cql_cpp
    assert set(profile.identity.engine.bundles) == {"cql", "fhirpath"}
    assert profile.identity.engine.bundles["cql"].sha256.status == MEASURED
    assert profile.identity.workload == _inputs("CMS50")["identity"].to_dict()
    assert len(profile.definitions) == 17 and len(profile.ctes) == 30
    assert profile.mapping_status.status == MEASURED
    assert profile.unattributed_cpu_share.status == MEASURED
    assert profile.limitations == list(LIMITATIONS)


def test_settings_are_restored_and_recorded(database: BenchmarkDatabase, sent: list[str]) -> None:
    profile = _capture(database, "CMS50", repeats=1)
    changed = [(c.name, c.set_to, c.restored_to) for c in profile.identity.settings.settings_changed_by_capture]
    assert ("enable_profiling", "json", "") in changed
    assert {c.name for c in profile.identity.settings.settings_changed_by_capture} <= {"enable_profiling", "temp_directory"}
    for name in RECORDED_SETTINGS:
        assert getattr(profile.identity.settings, name).status == MEASURED
    current = dict(database.conn.execute("SELECT name, value FROM duckdb_settings() WHERE name = 'enable_profiling'").fetchall())
    assert current == {"enable_profiling": None}
    assert [s for s in sent if s.startswith(("SET ", "RESET "))] == ["SET enable_profiling = 'json'", "RESET enable_profiling"]


# -- trivial, failing, repeats=0 -----------------------------------------------------


def _tiny(identity: WorkloadIdentity, repeats: int = 1) -> tuple[Profile, duckdb.DuckDBPyConnection]:
    connection = duckdb.connect(config={"allow_unsigned_extensions": True})
    connection.execute("CREATE TABLE resources(patient_ref VARCHAR, resourceType VARCHAR, resource VARCHAR, id VARCHAR)")
    connection.execute("INSERT INTO resources VALUES ('p1', 'Patient', '{}', 'p1')")
    profile = capture_profile(
        connection, identity=identity, cql_text=TRIVIAL_CQL, library_loader=None, populations={"IP": "IP"}, patient_ids=["p1"], repeats=repeats
    )
    return profile, connection


_TINY_IDENTITY = WorkloadIdentity("tiny", "1", "h", {"kind": "named", "name": "tiny"}, (), {"IP": ("IP",)}, None)


def test_a_trivial_statement_is_fully_labelled() -> None:
    profile, connection = _tiny(_TINY_IDENTITY)
    connection.close()
    assert profile.error is None
    assert profile.stages.execute_ms.median.status == MEASURED
    assert profile.results.status.value == 1
    assert_every_number_is_labelled(profile)
    assert Profile.from_dict(json.loads(json.dumps(profile.to_dict(), sort_keys=True))) == profile
    assert [(t.name, t.rows.value) for t in profile.inputs.tables] == [("resources", 1)]
    assert [(s.resource_type, s.rows.value, s.patients.value) for s in profile.inputs.patient_scoped] == [("Patient", 1, 1)]


def test_a_failing_statement_leaves_nothing_as_zero() -> None:
    """The statement fails at the plan stage (no ``resources`` table): every later
    number is ``unavailable`` with a reason, and the artifact still round-trips."""
    connection = duckdb.connect(config={"allow_unsigned_extensions": True})
    profile = capture_profile(
        connection, identity=_TINY_IDENTITY, cql_text=TRIVIAL_CQL, library_loader=None, populations={"IP": "IP"}, patient_ids=["p1"]
    )
    connection.close()
    assert profile.error is not None and profile.error.stage == "plan"
    assert profile.stages.parse_ms.status == MEASURED and profile.stages.plan_ms.status == UNAVAILABLE
    assert "failed at plan" in profile.stages.execute_ms.median.reason
    assert profile.operators.node_count.status == UNAVAILABLE and profile.operators.shape is None
    assert profile.results.status.status == UNAVAILABLE and profile.results.content is None
    assert profile.inputs.rows_scanned_engine.value is None
    assert profile.memory.query.peak_buffer_bytes.status == UNAVAILABLE
    count = assert_every_number_is_labelled(profile)
    assert count > 40
    assert Profile.from_dict(json.loads(json.dumps(profile.to_dict(), sort_keys=True))) == profile


def test_a_parse_failure_has_no_sql() -> None:
    connection = duckdb.connect(config={"allow_unsigned_extensions": True})
    profile = capture_profile(
        connection, identity=_TINY_IDENTITY, cql_text='library T version \'1\' using FHIR context Patient define "IP": ', library_loader=None, populations={"IP": "IP"}, patient_ids=["p1"]
    )
    connection.close()
    assert profile.error is not None and profile.error.stage == "parse"
    assert profile.sql is None and profile.identity.sql.bytes.status == UNAVAILABLE
    assert profile.stages.parse_ms.status == UNAVAILABLE and profile.stages.translate_ms.status == UNAVAILABLE
    assert profile.function_backends == []


def test_repeats_zero_plans_and_stops() -> None:
    profile, connection = _tiny(_TINY_IDENTITY, repeats=0)
    connection.close()
    assert profile.error is None and profile.stages.plan_ms.status == MEASURED
    assert profile.stages.execute_ms.samples == []
    assert profile.stages.execute_ms.median.status == UNAVAILABLE
    assert "repeats=0" in profile.stages.execute_ms.median.reason
    assert "repeats=0" in profile.stages.latency_ms.reason
    assert "repeats=0" in profile.operators.node_count.reason
    assert profile.identity.run.warmup == 0
    assert_every_number_is_labelled(profile)


def test_bad_arguments_are_refused_before_anything_runs() -> None:
    connection = duckdb.connect()
    base: dict[str, _t.Any] = {"cql_text": TRIVIAL_CQL, "populations": {"IP": "IP"}}
    with_identity: dict[str, _t.Any] = {**base, "identity": _TINY_IDENTITY}
    cases: list[dict[str, _t.Any]] = [
        {**base, "identity": "not an identity"},
        {**with_identity, "cql_text": "   "},
        {**with_identity, "populations": {}},
        {**with_identity, "populations": {"IP": ""}},
        {**with_identity, "populations": {"": "IP"}},
        {**with_identity, "parameters": 1},
        {**with_identity, "patient_ids": ["ok", 2]},
        {**with_identity, "repeats": -1},
        {**with_identity, "repeats": True},
        {**with_identity, "engine": "fast"},
        {**with_identity, "library_loader": 4},
    ]
    for case in cases:
        with pytest.raises(CaptureInputError):
            capture_profile(connection, **case)
    connection.close()


def test_a_profile_of_the_future_is_refused_by_the_reader() -> None:
    profile, connection = _tiny(_TINY_IDENTITY)
    connection.close()
    document = profile.to_dict()
    document["schema_version"] = "3"
    with pytest.raises(ProfileSchemaError, match="'3'"):
        Profile.from_dict(document)


# -- the unexpected backend, in a second process -------------------------------------


def test_engine_fallback_in_a_second_process() -> None:
    """A LOADed extension is permanent: the fallback profile comes from a fresh process."""
    code = """
import os, duckdb, json
from fhir4ds.workload.identity import WorkloadIdentity
from fhir4ds.profile.capture import capture_profile
con = duckdb.connect(config={"allow_unsigned_extensions": True})
con.execute("CREATE TABLE resources(patient_ref VARCHAR, resourceType VARCHAR, resource VARCHAR, id VARCHAR)")
ident = WorkloadIdentity("tiny", "1", "h", {"kind": "named", "name": "tiny"}, (), {"IP": ("IP",)}, None)
p = capture_profile(con, identity=ident, cql_text=os.environ["TINY_CQL"], library_loader=None, populations={"IP": "IP"}, patient_ids=["p1"], repeats=1, engine="fallback")
print(json.dumps({"mode": p.identity.engine.mode, "native": p.identity.engine.native.to_dict(), "backends": [[b.name, b.backend] for b in p.function_backends], "error": p.error.to_dict() if p.error else None, "profiled": p.stages.execute_ms.median.status}))
"""
    import os

    done = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=False, env={**os.environ, "TINY_CQL": TRIVIAL_CQL}
    )
    assert done.returncode == 0, done.stderr[-2000:]
    out = json.loads(done.stdout.strip().splitlines()[-1])
    assert out["mode"] == "fallback"
    assert out["native"] == {"fhirpath_cpp": False, "cql_cpp": False}
    assert [b for b in out["backends"] if b[1] == "python_only"]
    assert out["error"] is None and out["profiled"] == "measured"


def test_engine_as_is_reports_what_register_did() -> None:
    profile, connection = _tiny(_TINY_IDENTITY)
    connection.close()
    assert profile.identity.run.requested_engine == "as-is"
    assert profile.identity.engine.mode == "native"


# -- the definition and CTE mapping on the fixture measures (plan 5.5) ----------------------


@pytest.mark.parametrize("measure_id", [*LIGHT, HEAVY])
def test_every_definition_names_its_cte_and_has_a_status(database: BenchmarkDatabase, measure_id: str) -> None:
    profile = _capture(database, measure_id, repeats=1)
    from fhir4ds.profile.ctemap import MAIN_QUERY
    from fhir4ds.profile.schema import ATTRIBUTION_STATUSES

    from .test_ctemap import reconstruct, split_ctes

    assert profile.error is None
    assert reconstruct(profile.sql, split_ctes(profile.sql)) == profile.sql  # INV-8
    assert [c.name for c in profile.ctes] == [s.name for s in split_ctes(profile.sql)]
    assert len(profile.definitions) >= 15
    by_name = {c.name: c for c in profile.ctes}
    for row in profile.definitions:
        assert row.attribution_status in ATTRIBUTION_STATUSES, row.name
        assert row.reason and row.name
        for cte in row.ctes:
            assert by_name[cte].kind == "definition" and cte == row.name
        if row.attribution_status in ("measured", "shared", "estimated"):
            assert row.cpu_ms.status == MEASURED and row.cpu_share.status == MEASURED
        else:
            assert row.cpu_ms.status == UNAVAILABLE and row.cpu_share.status == UNAVAILABLE
    statuses = {row.attribution_status for row in profile.definitions}
    assert {"measured", "shared", "unavailable"} <= statuses
    kinds = {c.kind for c in profile.ctes}
    assert {"definition", "retrieve", "helper"} <= kinds
    assert profile.mapping_status.status == MEASURED
    assert profile.unattributed_cpu_share.status == MEASURED
    assert 0.0 < profile.unattributed_cpu_share.value < 1.0
    # the unattributed share is the complement of the 'measured' CTEs' shares
    measured_share = sum(
        by_name[row.name].cpu_share.value
        for row in profile.definitions
        if row.attribution_status == "measured"
    )
    assert profile.unattributed_cpu_share.value == pytest.approx(1.0 - measured_share, abs=1e-5)
    assert MAIN_QUERY in {name for c in profile.ctes for name in c.consumers}
    assert_every_number_is_labelled(profile)
    assert Profile.from_dict(json.loads(json.dumps(profile.to_dict(), sort_keys=True))) == profile



# -- temp_directory is restored to ITS PRIOR VALUE (REV-A, REV-011a) -------------------


def _empty_temp(connection: duckdb.DuckDBPyConnection) -> None:
    """The one prior value for which the capture sets ``temp_directory`` (plan 5.2 step 4).
    A fresh connection here holds ``.tmp``, so the empty value is set explicitly."""
    connection.execute("SET temp_directory = ''")
    assert _temp_setting(connection) == ""


def _temp_setting(connection: duckdb.DuckDBPyConnection) -> str:
    value = connection.execute(
        "SELECT value FROM duckdb_settings() WHERE name = 'temp_directory'"
    ).fetchone()[0]
    return str(value or "")


def _assert_temp_restored(profile: Profile, prior: str) -> None:
    change = next(c for c in profile.identity.settings.settings_changed_by_capture if c.name == "temp_directory")
    assert change.prior_to == prior and change.restored_to == prior
    assert change.set_to.startswith(tempfile.gettempdir()) and not Path(change.set_to).exists()
    assert Profile.from_dict(json.loads(json.dumps(profile.to_dict(), sort_keys=True))) == profile


def test_temp_directory_is_restored_to_the_empty_prior_value() -> None:
    """REV-A: prior ``''`` -> the capture's directory -> ``''`` again; a RESET would leave ``.tmp``."""
    connection = duckdb.connect(config={"allow_unsigned_extensions": True})
    connection.execute("CREATE TABLE resources(patient_ref VARCHAR, resourceType VARCHAR, resource VARCHAR, id VARCHAR)")
    connection.execute("INSERT INTO resources VALUES ('p1', 'Patient', '{}', 'p1')")
    _empty_temp(connection)
    try:
        profile = capture_profile(
            connection, identity=_TINY_IDENTITY, cql_text=TRIVIAL_CQL, library_loader=None,
            populations={"IP": "IP"}, patient_ids=["p1"],
        )
        assert profile.error is None
        assert _temp_setting(connection) == ""
    finally:
        connection.close()
    _assert_temp_restored(profile, "")


def test_temp_directory_is_restored_when_the_statement_fails() -> None:
    """The exception path (the statement fails at the plan stage) restores the prior value too."""
    connection = duckdb.connect(config={"allow_unsigned_extensions": True})
    _empty_temp(connection)
    try:
        profile = capture_profile(
            connection, identity=_TINY_IDENTITY, cql_text=TRIVIAL_CQL, library_loader=None,
            populations={"IP": "IP"}, patient_ids=["p1"],
        )
        assert profile.error is not None
        assert _temp_setting(connection) == ""
    finally:
        connection.close()
    _assert_temp_restored(profile, "")


def test_a_non_empty_temp_directory_is_not_changed() -> None:
    """The capture sets ``temp_directory`` only when it is empty; any other value is left alone."""
    prior = tempfile.mkdtemp(prefix="prior-temp-")
    connection = duckdb.connect(config={"allow_unsigned_extensions": True})
    try:
        connection.execute(f"SET temp_directory = '{prior}'")
        connection.execute("CREATE TABLE resources(patient_ref VARCHAR, resourceType VARCHAR, resource VARCHAR, id VARCHAR)")
        connection.execute("INSERT INTO resources VALUES ('p1', 'Patient', '{}', 'p1')")
        profile = capture_profile(
            connection, identity=_TINY_IDENTITY, cql_text=TRIVIAL_CQL, library_loader=None,
            populations={"IP": "IP"}, patient_ids=["p1"],
        )
        assert profile.error is None
        assert _temp_setting(connection) == prior
        assert [c.name for c in profile.identity.settings.settings_changed_by_capture] == ["enable_profiling"]
        assert Path(prior).is_dir()
    finally:
        connection.close()
        shutil.rmtree(prior, ignore_errors=True)


def test_a_failing_temp_directory_set_leaves_no_directory_behind(monkeypatch: pytest.MonkeyPatch) -> None:
    """REV-011a: the SET fails -> the directory the capture made is removed and the error propagates."""
    from fhir4ds.profile import capture as capture_module

    made: list[str] = []
    real_mkdtemp = tempfile.mkdtemp
    real_execute = capture_module._execute

    def spy_mkdtemp(*args: object, **kwargs: object) -> str:
        path = real_mkdtemp(prefix="fhir4ds-profile-")
        made.append(path)
        return path

    def refusing_execute(
        connection: duckdb.DuckDBPyConnection, sql: str, parameters: list | None = None
    ) -> duckdb.DuckDBPyConnection:
        if sql.startswith("SET temp_directory"):
            raise duckdb.Error("SET refused")
        return real_execute(connection, sql, parameters)

    monkeypatch.setattr(tempfile, "mkdtemp", spy_mkdtemp)
    monkeypatch.setattr(capture_module, "_execute", refusing_execute)
    connection = duckdb.connect(config={"allow_unsigned_extensions": True})
    _empty_temp(connection)
    try:
        with pytest.raises(duckdb.Error, match="SET refused"):
            capture_profile(
                connection, identity=_TINY_IDENTITY, cql_text=TRIVIAL_CQL, library_loader=None,
                populations={"IP": "IP"}, patient_ids=["p1"],
            )
        assert _temp_setting(connection) == ""
    finally:
        connection.close()
    assert made and not Path(made[0]).exists()


def test_consumers_of_the_cms50_statement_equal_the_reference_scan(database: BenchmarkDatabase) -> None:
    """REV-007: the linear ``consumers_of`` gives the reference (quadratic) scan's answer on
    the harness's CMS50 statement."""
    from fhir4ds.profile.ctemap import consumers_of, split_ctes
    from fhir4ds.profile.tests.test_ctemap import _reference_consumers

    sql = _capture(database, "CMS50", repeats=0).sql
    assert sql
    spans = split_ctes(sql)
    assert len(spans) >= 20
    assert consumers_of(sql, spans) == _reference_consumers(sql, spans)


# -- REV-011b/c: the warm-up's source text; a table without patient columns -------------


def _inputs_of(connection: duckdb.DuckDBPyConnection, sql: str, patient_ids: list[str]) -> Inputs:
    """``_Capture._inputs`` for a statement ``sql`` on ``connection``."""
    capture = _Capture(
        connection, identity=_TINY_IDENTITY, cql_text=TRIVIAL_CQL, library_loader=None,
        populations={"IP": "IP"}, parameters=None, patient_ids=patient_ids, repeats=0, plan=False,
        engine="as-is",
    )
    capture.sql = sql
    return capture._inputs()


def test_a_table_without_patient_columns_is_an_unavailable_patient_scoped_row() -> None:
    """INV-3: no silent gap. A table the statement reads that has no patient column gets one
    patient-scoped row whose figures are ``unavailable`` and name the missing columns."""
    connection = duckdb.connect(config={"allow_unsigned_extensions": True})
    try:
        connection.execute("CREATE TABLE other(x INT, resourceType VARCHAR)")
        connection.execute("CREATE TABLE resources(patient_ref VARCHAR, resourceType VARCHAR, resource VARCHAR, id VARCHAR)")
        connection.execute("INSERT INTO resources VALUES ('p1', 'Patient', '{}', 'p1')")
        inputs = _inputs_of(connection, "SELECT * FROM other UNION ALL SELECT resource FROM resources", ["p1"])
        nobody = _inputs_of(connection, "SELECT * FROM resources", [])
    finally:
        connection.close()
    by_table: dict[str, list[PatientScopedSize]] = {}
    for row in inputs.patient_scoped:
        by_table.setdefault(row.table, []).append(row)
    assert [t.name for t in inputs.tables] == ["other", "resources"]
    other = by_table["other"]
    assert len(other) == 1 and other[0].resource_type == ""
    assert other[0].rows.status == UNAVAILABLE and other[0].patients.status == UNAVAILABLE
    assert other[0].rows.value is None and other[0].patients.value is None
    assert "patient_ref" in other[0].rows.reason and "resourceType" not in other[0].rows.reason
    assert [(r.resource_type, r.rows.value) for r in by_table["resources"]] == [("Patient", 1)]
    # a profile that names no patient scopes nothing: said so per table, not left blank
    assert [(r.table, r.rows.status) for r in nobody.patient_scoped] == [("resources", UNAVAILABLE)]
    assert "names no patient" in nobody.patient_scoped[0].rows.reason


def test_the_first_run_figure_says_what_it_is() -> None:
    """REV-011b: the warm-up IS timed (it is what the figure holds); it is just not a sample."""
    profile, connection = _tiny(_TINY_IDENTITY)
    connection.close()
    source = profile.stages.execute_ms.first_run_ms.source
    assert "untimed" not in source
    assert "warm-up" in source and "timed" in source and "not among the samples" in source
