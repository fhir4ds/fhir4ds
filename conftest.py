"""Repository-root pytest configuration.

The hooks of the stall watchdog plugin (FHIR4-121) are exposed here by name. A
root conftest is the only place they can live for a ``python -m pytest`` run that
starts at the repository root, and re-exporting the functions (rather than
declaring ``pytest_plugins``) keeps the plugin importable without registering an
entry point into every pytest session that has the package installed.

The plugin makes a stalled sweep name the test it stopped on and abort with a
distinct exit status instead of presenting as "timed out with no data"; it prints
nothing at all when nothing stalls. See ``fhir4ds/tests/stall_watchdog.py``.
"""

from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent
if str(_ROOT) not in sys.path:
    # A run started from a subdirectory still needs ``fhir4ds`` importable here,
    # before pytest has inserted the rootdir for the test modules.
    sys.path.insert(0, str(_ROOT))

from fhir4ds.tests.stall_watchdog import (  # noqa: E402 - after the sys.path guard
    pytest_addoption,
    pytest_configure,
    pytest_runtest_logfinish,
    pytest_runtest_logstart,
    pytest_unconfigure,
)

__all__ = [
    "pytest_addoption",
    "pytest_configure",
    "pytest_runtest_logfinish",
    "pytest_runtest_logstart",
    "pytest_unconfigure",
]
