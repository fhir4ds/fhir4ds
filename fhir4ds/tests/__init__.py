"""Test harness support for this package.

``stall_watchdog`` is the pytest plugin that makes a stalled run name the test it
stopped on instead of presenting as "timed out with no data" (FHIR4-121). The
repository-root ``conftest.py`` re-exports its hooks, so it applies to every
``python -m pytest`` run that starts at the repository root.
"""
