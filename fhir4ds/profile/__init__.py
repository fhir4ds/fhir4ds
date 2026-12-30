"""Workload profiler: a passive, versioned record of ONE evaluation of a CQL
library on one connection (plan FEATURE_WORKLOAD_PROFILER v2).

``capture_profile`` (``fhir4ds.profile.capture``) is the entry point; it
returns a ``Profile`` (``fhir4ds.profile.schema``) whose every number carries
a ``status`` and a ``source``. ``operators`` turns the engine's ``EXPLAIN
ANALYZE`` JSON into operator families, top nodes, repeated predicates and
fanout; ``backends`` says which engine runs each function the statement uses; ``ctemap`` maps the
statement's CTEs to its CQL definitions with an attribution status.

Importing this package imports neither DuckDB nor the translator; only
``capture`` and ``bindings`` do (INV-7). The command line is ``fhir4ds profile
run|compare|report``; ``compare`` (``fhir4ds.profile.compare``) is pure and takes
its comparator and identity check from ``fhir4ds.profile.bindings``.
"""

from .backends import (
    BACKENDS,
    NATIVE_OR_BUILTIN,
    PYTHON_ONLY,
    PYTHON_PREFERRED,
    classify,
)
from .operators import FAMILIES, UnsupportedProfileError, analyze, detect_shape, family_of
from .schema import (
    LIMITATIONS,
    MEASURED,
    PROFILE_SCHEMA_VERSION,
    PROFILE_VERSION,
    TIMING_NOTE,
    UNAVAILABLE,
    JsonObject,
    JsonValue,
    Metric,
    Profile,
    ProfileSchemaError,
)

__all__ = [
    "PROFILE_SCHEMA_VERSION",
    "PROFILE_VERSION",
    "MEASURED",
    "UNAVAILABLE",
    "TIMING_NOTE",
    "LIMITATIONS",
    "FAMILIES",
    "BACKENDS",
    "PYTHON_ONLY",
    "PYTHON_PREFERRED",
    "NATIVE_OR_BUILTIN",
    "JsonValue",
    "JsonObject",
    "Metric",
    "Profile",
    "ProfileSchemaError",
    "UnsupportedProfileError",
    "analyze",
    "classify",
    "detect_shape",
    "family_of",
]
