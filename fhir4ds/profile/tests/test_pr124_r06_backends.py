"""PR124-R06: a DuckDB built-in is not a Python path. ``function_backends`` says, per name,
which catalogs PROVIDE it (``provided_by``) and what runs on the engine the profile ran on
(``execution``), true in native and in fallback mode."""

from __future__ import annotations

import dataclasses
import json

import pytest

import fhir4ds
from fhir4ds.profile import backends, report
from fhir4ds.profile import capture as capture_module
from fhir4ds.profile.backends import (
    NATIVE_OR_BUILTIN,
    PYTHON_ONLY,
    PYTHON_PREFERRED,
    UNAVAILABLE,
    classify,
)
from fhir4ds.profile.report import (
    FALLBACK_NOTE,
    FALLBACK_ROW,
    render_html,
    render_markdown,
)
from fhir4ds.profile.schema import MEASURED, FunctionBackend, Metric, Profile

BUILTIN, NATIVE, MACRO, PYTHON_UDF = (
    backends.DUCKDB_BUILTIN, backends.NATIVE_EXTENSION, backends.REGISTERED_MACRO, backends.PYTHON_UDF,
)
NATIVE_FLAGS = {"fhirpath_cpp": True, "cql_cpp": True}
FALLBACK_FLAGS = {"fhirpath_cpp": False, "cql_cpp": False}

#: Three catalogs as ``duckdb_functions()`` gives them. ``fhirpath_text`` and ``cqlDivide`` are
#: bundle names; ``concat`` is DuckDB's own scalar AND the CQL macro registered over it.
BARE = {"count": "aggregate", "lower": "scalar", "concat": "scalar"}
CQL_BUNDLE = {"cqldivide": "scalar"}
FHIRPATH_BUNDLE = {"fhirpath_text": "scalar"}
_BARE_NAMES = {name.lower() for name in BARE}
#: What each bundle ADDS; the bundles-only connection holds them and every built-in.
PROVIDERS = {"cql": {name.lower() for name in CQL_BUNDLE}, "fhirpath": {name.lower() for name in FHIRPATH_BUNDLE}}
BUNDLES = _BARE_NAMES | PROVIDERS["cql"] | PROVIDERS["fhirpath"]
PROFILED = {
    "count": "aggregate",
    "lower": "scalar",
    "coalesce": "scalar",  # fhir4ds's own: a bare connection does not list it (grammar, 1.5.6)
    "concat": "macro|scalar",  # DuckDB's own scalar AND the CQL macro registered over it
    "cqldivide": "scalar",
    "fhirpath_text": "scalar",
    "cqlsomehelper": "macro",
    "py_only": "scalar",
}


def _rows(sql: str, flags: dict[str, bool], **overrides: object) -> dict[str, FunctionBackend]:
    arguments: dict[str, object] = {
        "catalog": PROFILED, "bare_catalog": BARE, "native_names": BUNDLES, "native_providers": PROVIDERS,
        "preferred": set(), "flags": flags,
    }
    arguments.update(overrides)
    return {row.name: row for row in classify(sql, **arguments)}


SQL = "SELECT count(*), lower(x), coalesce(a, b), concat(a, b), CQLDivide(a, b), fhirpath_text(r, 'a'), CQLSomeHelper(a), py_only(a) FROM t"


@pytest.mark.parametrize("flags", [NATIVE_FLAGS, FALLBACK_FLAGS], ids=["native", "fallback"])
@pytest.mark.parametrize("name", ["count", "lower"])
def test_a_duckdb_builtin_runs_in_duckdb_in_both_engine_modes(flags: dict[str, bool], name: str) -> None:
    row = _rows(SQL, flags)[name]
    assert row.backend == NATIVE_OR_BUILTIN  # the plan's class is kept
    assert row.provided_by == [BUILTIN]
    assert row.execution.status == MEASURED and row.execution.value == "DuckDB built-in"


def test_a_cql_and_a_fhirpath_function_run_in_cpp_natively_and_in_python_on_the_fallback_engine() -> None:
    for name in ("cqldivide", "fhirpath_text"):
        native = _rows(SQL, NATIVE_FLAGS)[name]
        fallback = _rows(SQL, FALLBACK_FLAGS)[name]
        assert native.provided_by == fallback.provided_by == [NATIVE]
        assert native.execution.value == "C++ extension function"
        assert fallback.execution.value == "Python fallback implementation (fallback engine)"
        assert native.backend == fallback.backend == NATIVE_OR_BUILTIN


def test_a_registered_macro_is_labelled_as_a_macro() -> None:
    for flags in (NATIVE_FLAGS, FALLBACK_FLAGS):
        row = _rows(SQL, flags)["cqlsomehelper"]
        assert row.backend == PYTHON_ONLY and row.provided_by == [MACRO]
        assert row.execution.value == (
            "SQL macro defined at registration; expanded by the engine, no Python at run time"
        )


def test_a_python_udf_is_labelled_as_one() -> None:
    for flags in (NATIVE_FLAGS, FALLBACK_FLAGS):
        row = _rows(SQL, flags)["py_only"]
        assert row.provided_by == [PYTHON_UDF] and row.execution.value == "Python UDF registered by fhir4ds"


def test_a_registered_macro_over_a_builtins_name_says_it_shadows_the_builtin() -> None:
    """``concat`` as the real catalogs give it: DuckDB's scalar and the CQL ``Concat`` macro.
    PR124-R2-010: measured on DuckDB 1.5.6 and 2.0.1 - a macro of a built-in's name WINS name
    resolution (``concat(1, 2)`` answers ``'12'`` on a bare connection and raises the CQL
    macro's own "CQL Concat requires String operands" on a registered one), so what runs is the
    macro: the label is stated, not left as "cannot be established"."""
    for flags in (NATIVE_FLAGS, FALLBACK_FLAGS):
        row = _rows(SQL, flags)["concat"]
        assert row.backend == NATIVE_OR_BUILTIN
        assert row.provided_by == [BUILTIN, MACRO]
        assert row.execution.value == (
            "SQL macro defined at registration (shadows the DuckDB built-in of the same name); "
            "expanded by the engine, no Python at run time"
        )


def test_the_registered_macro_really_wins_over_the_builtin_on_this_duckdb() -> None:
    import duckdb

    bare = duckdb.connect()
    try:
        assert bare.execute("SELECT concat(1, 2)").fetchone()[0] == "12"
    finally:
        bare.close()
    connection = duckdb.connect(config={"allow_unsigned_extensions": True})
    try:
        fhir4ds.register(connection)
        with pytest.raises(duckdb.InvalidInputException, match="CQL Concat requires String operands"):
            connection.execute("SELECT concat(1, 2)").fetchall()
    finally:
        connection.close()


def test_several_providers_are_never_resolved_by_guess() -> None:
    """Whatever the provider set, the sentence names every provider and resolves nothing.
    (Two catalogs give ``[duckdb_builtin, registered_macro]`` - the macro shadows the built-in,
    the test above; a
    Python UDF under a built-in's name and type is invisible to a comparison by name, which the
    limitation says.)"""
    for providers, words in (
        ([BUILTIN, PYTHON_UDF], "provided by DuckDB built-in and Python UDF"),
        ([BUILTIN, NATIVE, PYTHON_UDF], "provided by DuckDB built-in, C++ extension function and Python UDF"),
        ([PYTHON_UDF, MACRO], "provided by Python UDF and registered macro"),
    ):
        metric = backends._execution("f", providers, preferred=False, native_providers=None, flags=NATIVE_FLAGS)
        assert metric.status == MEASURED and str(metric.value) == f"cannot be established by name: {words}", providers


def test_the_desktop_rule_for_a_python_preferred_name_is_stated() -> None:
    row = _rows(SQL, NATIVE_FLAGS, preferred={"concat"})["concat"]
    assert row.backend == PYTHON_PREFERRED and row.provided_by == [BUILTIN, PYTHON_UDF, MACRO]  # the shadow list names a Python implementation
    assert row.execution.value == backends.EXEC_PREFERRED
    assert "_PYTHON_PREFERRED_CPP_CONFLICTS" in row.execution.value and "Python implementation is preferred" in row.execution.value


def test_a_mixed_engine_decides_per_the_extension_that_provides_the_name() -> None:
    mixed = {"fhirpath_cpp": True, "cql_cpp": False}
    rows = _rows(SQL, mixed)
    assert rows["fhirpath_text"].execution.value == "C++ extension function (provided by the fhirpath extension)"
    assert rows["cqldivide"].execution.value == "Python fallback implementation (fallback engine) (the cql extension is not loaded)"
    # the other way round
    rows = _rows(SQL, {"fhirpath_cpp": False, "cql_cpp": True})
    assert rows["cqldivide"].execution.value == "C++ extension function (provided by the cql extension)"
    assert rows["fhirpath_text"].execution.value.startswith("Python fallback implementation (fallback engine)")
    assert rows["count"].execution.value == "DuckDB built-in"


def test_a_mixed_engine_never_guesses_a_name_it_cannot_attribute() -> None:
    row = _rows(SQL, {"fhirpath_cpp": True, "cql_cpp": False}, native_providers=None)["cqldivide"]
    assert row.execution.value.startswith("cannot be established")
    assert "one native bundle is loaded and the other is not" in row.execution.value


def test_an_unreadable_catalog_leaves_execution_unavailable_with_the_reason() -> None:
    row = _rows("SELECT count(*) FROM t", NATIVE_FLAGS, bare_catalog=None, bare_unavailable_reason="duckdb.connect() failed: x")["count"]
    assert row.backend == NATIVE_OR_BUILTIN  # the class does not depend on the bare catalog
    assert row.execution.status == UNAVAILABLE and "duckdb.connect() failed: x" in row.execution.reason
    row = _rows("SELECT count(*) FROM t", NATIVE_FLAGS, native_names=set(), native_unavailable_reason="no bundle")["count"]
    assert row.backend == UNAVAILABLE and row.execution.status == UNAVAILABLE
    assert "no bundle" in row.execution.reason and row.provided_by == []
    # a name the bundles do not provide needs no bare catalog: it is fhir4ds's, by exclusion
    row = _rows(SQL, NATIVE_FLAGS, bare_catalog=None, bare_unavailable_reason="duckdb.connect() failed: x")["py_only"]
    assert row.execution.value == "Python UDF registered by fhir4ds"


# -- the real catalogs -------------------------------------------------------------------------


def test_the_real_catalogs_tell_the_same_story() -> None:
    """``capture`` builds the three catalogs on this DuckDB: the bare one (a fresh connection
    with no fhir4ds registration), the bundles-only one per bundle, and a registered one."""
    import duckdb

    bare, elapsed, why = capture_module._bare_catalog()
    assert why is None and bare and elapsed is not None and elapsed < 5000
    providers, why = capture_module._native_catalogs(capture_module.native_slots.suffix_for(duckdb.__version__ or ""))
    assert why is None, why
    connection = duckdb.connect(config={"allow_unsigned_extensions": True})
    try:
        native = fhir4ds.register(connection)
        profiled = capture_module._profiled_catalog(connection)
    finally:
        connection.close()
    sql = "SELECT count(*), lower(x), fhirpath_text(r, 'a'), coalesce(a, b), concat(a, b) FROM t"
    assert "macro" not in bare["lower"] and "macro" in profiled["lower"]  # DuckDB's scalar, fhir4ds's macro
    flags = {name: bool(native[name]) for name in ("fhirpath_cpp", "cql_cpp")}
    rows = {row.name: row for row in capture_module._backends.classify(
        sql, catalog=profiled, native_names=set().union(*providers.values()) if providers else set(),
        native_providers=providers, preferred=capture_module.python_preferred_functions(), flags=flags,
        bare_catalog=bare,
    )}
    assert rows["count"].provided_by == [BUILTIN] and rows["count"].execution.value == "DuckDB built-in"
    # measured 2026-12-22 on 1.5.6: the registration adds a `lower` and a `concat` MACRO over DuckDB's scalars
    assert rows["lower"].provided_by == [BUILTIN, MACRO] and rows["concat"].provided_by == [BUILTIN, MACRO]
    assert all(r.execution.value.startswith("SQL macro defined at registration (shadows the DuckDB built-in")
               for r in (rows["lower"], rows["concat"]))
    # coalesce: whatever this DuckDB lists, the provider set follows the three catalogs by definition
    expected = [
        provider for provider, here in (
            (BUILTIN, "coalesce" in bare), (NATIVE, "coalesce" in (set().union(*providers.values()) if providers else set())),
        ) if here
    ] or [PYTHON_UDF]
    assert rows["coalesce"].provided_by == expected, rows["coalesce"]
    assert rows["fhirpath_text"].provided_by == [NATIVE]
    assert "fhirpath" in providers and "fhirpath_text" in providers["fhirpath"]
    # Markdown and HTML tell the same story for those three rows
    from .test_capture import _TINY_IDENTITY, _tiny

    profile, connection = _tiny(_TINY_IDENTITY)
    connection.close()
    profile = dataclasses.replace(profile, function_backends=list(rows.values()))
    markdown, page = render_markdown(profile), render_html(profile)
    assert rows["count"].execution.value == "DuckDB built-in"
    for row in rows.values():
        line = next(line for line in markdown.splitlines() if f"| {row.name} |" in line)
        assert f"| {row.name} | {row.backend} | {report.figure(row.execution)} |" in line, (row.name, line)
        assert f"<td>{row.name}</td><td>{row.backend}</td><td>{report.figure(row.execution)}</td>" in page, row.name


# -- the capture, the artifact and the report -----------------------------------------------------


def _tiny(mode: str) -> Profile:
    from .test_capture import _TINY_IDENTITY, _tiny

    profile, connection = _tiny(_TINY_IDENTITY)
    connection.close()
    document = profile.to_dict()
    document["identity"]["engine"]["mode"] = mode
    document["identity"]["engine"]["native"] = {"fhirpath_cpp": mode == "native", "cql_cpp": mode == "native"}
    return Profile.from_dict(json.loads(json.dumps(document)))


def test_the_capture_records_what_runs_and_the_report_prints_it() -> None:
    profile = _tiny("native")
    rows = {row.name: row for row in profile.function_backends}
    assert rows and all(row.provided_by and row.execution.status == MEASURED for row in rows.values())
    assert all(row.provided_by == sorted(set(row.provided_by)) for row in rows.values())
    assert all(set(row.provided_by) <= {BUILTIN, NATIVE, MACRO, PYTHON_UDF} for row in rows.values())
    assert any(NATIVE in row.provided_by and row.execution.value == "C++ extension function" for row in rows.values())
    assert not [row for row in rows.values() if BUILTIN in row.provided_by], "the tiny statement names no built-in"
    # the cost of the bare catalog read is a figure of the artifact
    assert profile.catalogs.bare_read_ms.status == MEASURED and profile.catalogs.bare_read_ms.value >= 0
    for text in (render_markdown(profile), render_html(profile)):
        assert "textual occurrences in the statement (an estimate, not a call count)" in text
        assert FALLBACK_NOTE not in text


def test_a_fallback_report_keeps_builtins_in_duckDB_and_says_which_functions_run_in_python() -> None:
    profile = _tiny("fallback")
    rows = {row.name: row for row in profile.function_backends}
    # a DuckDB built-in, put into this fallback profile as the catalogs give it
    row = _rows("SELECT count(*) FROM t", FALLBACK_FLAGS)["count"]
    builtins = [dataclasses.replace(row, name="count")]
    rows["count"] = builtins[0]
    # on the fallback engine the capture labels a bundle-only function with FALLBACK_ROW
    # (classify() decides it by the flags: pinned above); this profile was captured natively,
    # so the rendering under test gets those rows as the capture would give them
    fallback_rows = [dataclasses.replace(row, execution=Metric(FALLBACK_ROW, MEASURED, "test")) for row in rows.values()
                     if row.provided_by == [NATIVE]]
    assert fallback_rows
    profile = dataclasses.replace(profile, function_backends=[*fallback_rows, builtins[0]])
    markdown, page = render_markdown(profile), render_html(profile)
    import html as _html

    assert FALLBACK_NOTE in markdown and _html.escape(FALLBACK_NOTE) in page
    assert "In a fallback profile every function runs in Python" not in markdown + page
    for row in fallback_rows:
        for text in (markdown, page):
            assert any(row.name in line and FALLBACK_ROW in line for line in text.splitlines()), row.name
    for row in builtins:
        for text in (markdown, page):
            if text is markdown:
                line = next(line for line in text.splitlines() if f"| {row.name} |" in line)
            else:  # the HTML body is one line: the row's own <tr> element
                line = next(part + "</tr>" for part in text.split("<tr>") if part.startswith(f"<td>{row.name}</td>"))
            assert report.figure(row.execution) in line and FALLBACK_ROW not in line, line
    assert not [line for line in markdown.splitlines() if "| count |" in line and "fallback" in line.lower()]


