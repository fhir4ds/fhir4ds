"""fhir4ds benchmark harnesses (see AGENTS.md).

This file exists so the repository's ``benchmarks`` directory is a REGULAR
package. Without it, ``import benchmarks`` resolves to a third-party
``benchmarks`` package if one is installed (a regular package on the path
beats a namespace-package portion earlier on the path), and
``pytest benchmarks/`` fails to collect
``benchmarks/runner/tests/test_update_dqm_baseline.py`` with
``ModuleNotFoundError: No module named 'benchmarks.runner'``.
"""
