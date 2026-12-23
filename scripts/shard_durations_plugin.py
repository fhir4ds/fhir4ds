"""Record every test's duration by node id (WP-70).

Use in ONE full local run of the sweep::

    PYTHONPATH=scripts python -m pytest -n 8 -q -p no:cacheprovider \\
        -p shard_durations_plugin --durations-out=.github/test-durations.json

The file is the balance table for ``scripts/shard_testpaths.py plan``. It is
regenerated when the suite changes shape; it never decides what runs. Only the
xdist controller writes it; with ``-n`` the durations are gathered from the
reports the workers send back.
"""

from __future__ import annotations

import json
from pathlib import Path

_durations: dict[str, float] = {}


def pytest_addoption(parser):
    group = parser.getgroup("shard-durations")
    group.addoption("--durations-out", default=".github/test-durations.json")


def pytest_runtest_logreport(report):
    if report.when == "call":
        _durations[report.nodeid] = float(report.duration)


def pytest_sessionfinish(session, exitstatus):
    # Under pytest-xdist the plugin is forwarded to every worker and each worker
    # session reaches this hook too; only the controller writes the file.
    if hasattr(session.config, "workerinput"):
        return
    out = Path(session.config.getoption("--durations-out", ".github/test-durations.json"))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(_durations, indent=1, sort_keys=True) + "\n", encoding="utf-8")
