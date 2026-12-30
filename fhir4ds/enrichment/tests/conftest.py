"""pytest configuration for the enrichment tests that need medterm4ds.

``test_enrichment_engine.py`` imports medterm4ds, which pulls the native ML stack into the
process. The isolation plugin (FHIR4-103, ``fhir4ds.cql.tests.integration.ml_isolation``)
makes a module marked ``ml`` run in a child process, so the shared pytest process never
imports medterm4ds (``test_ml_isolation_fhir4_103`` asserts exactly that).

The plugin's hooks are also re-exported by ``fhir4ds/cql/tests/integration/conftest.py``.
That conftest does not act on modules outside its own directory, so the collection and
run hooks here are scoped to this directory and always on; the option declaration is
idempotent in the plugin; the marker registration and the terminal summary are left to
that conftest when it is loaded (the full ``testpaths`` sweep collects both).
A conftest this deep must not declare ``pytest_plugins`` (pytest refuses it outside a
top-level conftest).
"""

from __future__ import annotations

from pathlib import Path

import pytest

from fhir4ds.cql.tests.integration import ml_isolation

_INTEGRATION_CONFTEST = str(Path(ml_isolation.__file__).with_name("conftest.py"))
_HERE = Path(__file__).resolve().parent


def _active(config: pytest.Config) -> bool:
    """Whether this conftest is the one driving the isolation plugin."""
    return not config.pluginmanager.has_plugin(_INTEGRATION_CONFTEST)


def pytest_addoption(parser: pytest.Parser) -> None:
    # Idempotent in the plugin: safe to call when the integration conftest also does.
    ml_isolation.pytest_addoption(parser)


def pytest_configure(config: pytest.Config) -> None:
    if _active(config):
        ml_isolation.pytest_configure(config)


@pytest.hookimpl(tryfirst=True)
def pytest_pycollect_makemodule(module_path: Path, parent):
    if _HERE not in module_path.parents:
        return None  # another directory's conftest decides
    return ml_isolation.pytest_pycollect_makemodule(module_path, parent)


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_protocol(item: pytest.Item, nextitem: pytest.Item | None):
    if not isinstance(item, ml_isolation.MLItem) or _HERE not in item.path.parents:
        return None
    return ml_isolation.pytest_runtest_protocol(item, nextitem)


def pytest_runtest_logreport(report: pytest.TestReport) -> None:
    # Child side only: the plugin's own function returns at once unless it is in a child.
    ml_isolation.pytest_runtest_logreport(report)


def pytest_terminal_summary(
    terminalreporter: pytest.TerminalReporter, exitstatus: int, config: pytest.Config
) -> None:
    if _active(config):
        ml_isolation.pytest_terminal_summary(terminalreporter, exitstatus, config)
