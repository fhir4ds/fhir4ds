"""v0.0.29 Domain 10 QA findings — installation and environment.

QA-D10-002 (MED) the CQL loader's Python-fallback downgrade was invisible at the
    default logging level and ``register()`` answered ``None`` (no engine status),
    unlike its FHIRPath twin. The dead mid-session ``SET allow_unsigned_extensions``
    retry is also pinned as gone: DuckDB rejects that setting once a database is
    running, so the branch could only ever fall through.
QA-D10-005 (LOW) ``hatch build`` announced "Python UDF fallback will be used at
    runtime" for slots whose committed bundle DOES ship as package data.
QA-D10-006 (LOW) a missing pandas raised a bare ``ModuleNotFoundError`` instead of
    naming the ``[measures]`` extra.
"""

from __future__ import annotations

import logging
import os
import re
import subprocess
import sys
from pathlib import Path

import duckdb
import pytest

import fhir4ds
from fhir4ds.cql.duckdb import extension as cql_extension

REPO_ROOT = Path(__file__).resolve().parents[2]


# ---------------------------------------------------------------------------
# QA-D10-002 — the CQL downgrade must be visible at the default level
# ---------------------------------------------------------------------------


def _fhir4ds_warnings(caplog: pytest.LogCaptureFixture) -> list[str]:
    """Loader records at WARNING+ (what a default-configured root sees).

    The loaders log under their own module names (``duckdb_cql``,
    ``duckdb_fhirpath``) plus ``fhir4ds.*``; third-party noise (pint's registry
    warnings, for one) is not ours and must not satisfy the assertion.
    """
    return [
        record.getMessage()
        for record in caplog.records
        if record.levelno >= logging.WARNING
        and record.name.startswith(("fhir4ds", "duckdb_cql", "duckdb_fhirpath"))
    ]


@pytest.fixture(scope="module")
def plain_connection() -> duckdb.DuckDBPyConnection:
    """A default ``duckdb.connect()`` — NOT create_connection().

    ``create_connection()`` sets ``allow_unsigned_extensions``, which loads the
    native engine and never exercises the downgrade path.
    """
    con = duckdb.connect()
    yield con
    con.close()


def test_cql_register_returns_engine_status(
    plain_connection: duckdb.DuckDBPyConnection,
) -> None:
    """``register()`` answers the same mapping as ``fhir4ds.register``."""
    result = cql_extension.register(plain_connection, include_fhirpath=False)
    assert isinstance(result, dict), result
    assert set(result) == {"fhirpath_cpp", "cql_cpp"}
    # include_fhirpath=False says nothing about the FHIRPath engine.
    assert result["fhirpath_cpp"] is None
    assert isinstance(result["cql_cpp"], bool)


def test_a_fallback_downgrade_warns_with_the_remedy(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Python fallback is a WARNING naming the fix — never a silent downgrade.

    ``duckdb.__version__`` is spoofed to an unsupported line so the fallback is
    deterministic on both an unsigned dev tree and a signed wheel (where the real
    LOAD succeeds and no warning is due).
    """
    caplog.set_level(logging.WARNING)  # the root default; installed this way so
    #                                    an INFO-only message cannot pass
    original = duckdb.__version__
    duckdb.__version__ = "1.4.3"
    # FHIR4-151: without the override this release is an explicit error; with
    # it the downgrade happens and must still be a WARNING naming the fix.
    monkeypatch.setenv("FHIR4DS_ALLOW_PYTHON_FALLBACK", "1")
    con = duckdb.connect()
    try:
        result = cql_extension.register(con, include_fhirpath=False)
    finally:
        con.close()
        duckdb.__version__ = original

    assert result["cql_cpp"] is False
    messages = _fhir4ds_warnings(caplog)
    assert messages, "a silent Python fallback: no fhir4ds record at WARNING+"
    joined = " ".join(messages)
    # The remedy is the point: name the supported versions and the override.
    assert "FHIR4DS_ALLOW_PYTHON_FALLBACK" in joined and "slower" in joined, joined
    assert "1.5.6" in joined and "2.0.1" in joined, joined


def test_the_real_downgrade_warns_too(
    plain_connection: duckdb.DuckDBPyConnection, caplog: pytest.LogCaptureFixture
) -> None:
    """Whatever the reason the native bundle did not load, the user is told."""
    caplog.set_level(logging.WARNING)
    con = duckdb.connect()
    try:
        result = cql_extension.register(con, include_fhirpath=False)
        messages = _fhir4ds_warnings(caplog)
    finally:
        con.close()

    if result["cql_cpp"]:
        return  # native engine: nothing degraded, so nothing to warn about
    assert messages, "fell back to Python UDFs with no fhir4ds record at WARNING+"
    assert any(
        "allow_unsigned_extensions" in m or "Python UDF" in m or "bundle" in m
        for m in messages
    ), messages


def test_the_dead_mid_session_unsigned_retry_is_gone() -> None:
    """``SET allow_unsigned_extensions`` can never succeed mid-session.

    DuckDB answers "Cannot change allow_unsigned_extensions setting while
    database is running", so the retry only ever reached its fall-through log.
    Pinned at the source because the branch is unreachable by construction.
    """
    source = Path(cql_extension.__file__).read_text(encoding="utf-8")
    # The CALL is what must be gone; prose in a comment may still name the
    # statement to explain why it cannot work.
    assert not re.search(r"execute\(\s*[\"']\s*SET\s+allow_unsigned_extensions", source)


def test_register_cql_alias_returns_the_same_shape(
    plain_connection: duckdb.DuckDBPyConnection,
) -> None:
    result = cql_extension.register_cql(plain_connection, include_fhirpath=False)
    assert set(result) == {"fhirpath_cpp", "cql_cpp"}


def test_the_fhirpath_twin_reports_native_status_on_create_connection() -> None:
    """The documented native path still loads and reports True for both halves."""
    con = fhir4ds.create_connection()
    try:
        cql = cql_extension.register(con, include_fhirpath=True)
    finally:
        con.close()
    # create_connection() allows unsigned extensions, so the dev bundle loads.
    assert cql["cql_cpp"] is True, cql
    assert cql["fhirpath_cpp"] is True, cql


# ---------------------------------------------------------------------------
# QA-D10-005 — the build hook must not announce a fallback that does not happen
# ---------------------------------------------------------------------------


def _hook_with_app(app: _RecordingApp, hatch_build) -> object:
    """A CustomBuildHook with a recording hatchling application.

    ``BuildHookInterface.app`` is a read-only property (and its backing
    attribute is name-mangled), so the hook is subclassed with the property
    overridden and hatchling's constructor skipped: nothing here needs a build.
    """

    class _TestHook(hatch_build.CustomBuildHook):
        @property
        def app(self):  # noqa: D401 - the hook only ever calls display_*
            return app

    return _TestHook.__new__(_TestHook)


class _RecordingApp:
    def __init__(self) -> None:
        self.infos: list[str] = []
        self.warnings: list[str] = []

    def display_info(self, message: str) -> None:
        self.infos.append(message)

    def display_warning(self, message: str) -> None:
        self.warnings.append(message)


@pytest.mark.parametrize(
    "filename",
    ["fhirpath.duckdb201_extension", "cql.duckdb201_extension"],
)
def test_a_committed_bundle_is_reported_as_shipped(
    filename: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No build-tree candidate + a committed bundle = it SHIPS, and we say so.

    Runs in an isolated tree so the hook cannot copy anything into the repo: the
    destination holds the committed bundle and nothing else exists to find.
    """
    import hatch_build

    cfg = next(c for c in hatch_build.EXTENSIONS if c["filename"] == filename)
    committed = tmp_path / cfg["dst_dir"] / cfg["filename"]
    committed.parent.mkdir(parents=True)
    committed.write_bytes(b"committed-bundle-placeholder")

    monkeypatch.chdir(tmp_path)
    hook = _hook_with_app(_RecordingApp(), hatch_build)
    build_data: dict = {}
    hook._bundle_extension(cfg, build_data)

    assert committed.read_bytes() == b"committed-bundle-placeholder", "the committed bundle was clobbered"
    joined = " ".join(hook.app.infos)
    assert "raise at runtime" not in joined, joined
    assert "package data" in joined and filename in joined, joined


def test_an_absent_bundle_still_announces_the_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The truthful half: with no bundle anywhere, the fallback message is right."""
    import hatch_build

    cfg = next(c for c in hatch_build.EXTENSIONS if c["filename"] == "cql.duckdb201_extension")
    monkeypatch.chdir(tmp_path)
    hook = _hook_with_app(_RecordingApp(), hatch_build)
    hook._bundle_extension(cfg, {})

    joined = " ".join(hook.app.infos)
    assert "will raise at runtime" in joined and "FHIR4DS_ALLOW_PYTHON_FALLBACK" in joined, joined


# ---------------------------------------------------------------------------
# QA-D10-006 — a missing pandas names its extra
# ---------------------------------------------------------------------------


def test_missing_pandas_names_the_measures_extra() -> None:
    """``from fhir4ds.dqm.evaluator import MeasureEvaluator`` must say what to install.

    Blocked in a CHILD process (``sys.modules['pandas'] = None`` makes the import
    raise ImportError) so this test never disturbs the parent's pandas.
    """
    code = (
        "import sys; sys.modules['pandas'] = None\n"
        "try:\n"
        "    from fhir4ds.dqm.evaluator import MeasureEvaluator\n"
        "except ImportError as exc:\n"
        "    print('IMPORTERROR:', exc)\n"
        "else:\n"
        "    print('IMPORTED')\n"
    )
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO_ROOT)
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        cwd=str(REPO_ROOT),
        env=env,
        timeout=180,
    )
    assert proc.returncode == 0, proc.stderr
    assert "IMPORTERROR:" in proc.stdout, proc.stdout + proc.stderr
    message = proc.stdout.split("IMPORTERROR:", 1)[1]
    assert "fhir4ds-v2[measures]" in message, message
    assert "ModuleNotFoundError" not in message, message


def test_the_hook_takes_a_fresh_build_from_the_slots_own_release_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """FHIR4-151 review: the build tree names its output `<name>.duckdb_extension`
    inside `repository/v<release>/`; the hook must pick that up for the slot's
    release and copy it under the slot's bundled filename — and must never take
    a binary built for another release."""
    import hatch_build

    cfg = next(c for c in hatch_build.EXTENSIONS if c["filename"] == "fhirpath.duckdb201_extension")
    assert cfg["duckdb"] == "2.0.1"
    monkeypatch.chdir(tmp_path)
    for release, payload in (("v2.0.0", b"built-for-2.0.0"), ("v2.0.1", b"built-for-2.0.1")):
        built = tmp_path / cfg["cpp_dir"] / "build" / "release" / "repository" / release / "linux_amd64"
        built.mkdir(parents=True)
        (built / "fhirpath.duckdb_extension").write_bytes(payload)
    committed = tmp_path / cfg["dst_dir"] / cfg["filename"]
    committed.parent.mkdir(parents=True)
    committed.write_bytes(b"committed-bundle-placeholder")

    _hook_with_app(_RecordingApp(), hatch_build)._bundle_extension(cfg, {})

    assert committed.read_bytes() == b"built-for-2.0.1"
