"""The Markdown and HTML report (plan 5.7): section order, escaping, AC3 and INV-4."""

from __future__ import annotations

import dataclasses
import html
import json
import re

from fhir4ds.profile import report
from fhir4ds.profile.backends import PYTHON_ONLY, REGISTERED_MACRO
from fhir4ds.profile.backends import PYTHON_UDF as PROVIDER_PYTHON_UDF
from fhir4ds.profile.report import (
    PYTHON_MACRO,
    PYTHON_UDF,
    figure,
    render_html,
    render_markdown,
    render_reports,
)
from fhir4ds.profile.schema import (
    MEASURED,
    TIMING_NOTE,
    CteRow,
    FunctionBackend,
    Metric,
    Profile,
    Stages,
)

from .test_capture import _TINY_IDENTITY, _tiny

HOSTILE = 'A <b> & "x" </script>'
SECTIONS = [
    "## Stages", "## Input sizes", "## Memory", "## Operator families", "## Top operators",
    "## Repeated predicates", "## Function backends", "## Definitions and attribution", "## CTE SQL",
    "## Limitations",
]


def _profile() -> Profile:
    profile, connection = _tiny(_TINY_IDENTITY)
    connection.close()
    sql = profile.sql or ""
    cte = CteRow(
        name=HOSTILE, kind="definition", start=0, end=min(len(sql), 40),
        bytes=Metric(40, MEASURED, "len"), plan_node=True, consumers=["<main query>"],
        cpu_ms=Metric(1.5, MEASURED, "x", unit="ms"), cpu_share=Metric(0.25, MEASURED, "y", unit="share"),
        rows=Metric(3, MEASURED, "z", unit="rows"),
    )
    row = dataclasses.replace(profile.definitions[0], name=HOSTILE, ctes=[HOSTILE], consumers=["<main query>"])
    backends = [
        FunctionBackend("py_udf_x", PYTHON_ONLY, "s", "scalar", Metric(2, MEASURED, "n"), [PROVIDER_PYTHON_UDF], Metric("Python UDF registered by fhir4ds", MEASURED, "s")),
        FunctionBackend("a_macro_x", PYTHON_ONLY, "s", "macro", Metric(5, MEASURED, "n"), [REGISTERED_MACRO], Metric("SQL macro defined at registration; expanded by the engine, no Python at run time", MEASURED, "s")),
        *profile.function_backends,
    ]
    profile = dataclasses.replace(profile, ctes=[cte, *profile.ctes], definitions=[row, *profile.definitions[1:]],
                                   function_backends=backends)
    return dataclasses.replace(profile, stages=_fixed_stages(profile.stages))


def _fixed_stages(stages: Stages) -> Stages:
    """Stage timings pinned to values no other figure in this profile can take.

    The tiny capture behind ``_profile`` is real, so its timings change on every run; a
    timing that happened to render as ``1.5 ms`` equalled the synthetic CTE's thread time
    below ``## Input sizes`` and failed INV-4's check on the wrong figure.
    """
    def ms(value: float) -> Metric:
        return Metric(value, MEASURED, "fixed by the test", unit="ms")
    return dataclasses.replace(
        stages,
        parse_ms=ms(11.111), prepare_metadata_ms=ms(22.222), generate_sql_ms=ms(33.333),
        translate_ms=ms(55.555), plan_ms=ms(44.444),
        execute_ms=dataclasses.replace(
            stages.execute_ms, samples=[ms(123.456)], median=ms(123.456), min=ms(123.456),
            max=ms(123.456), first_run_ms=ms(234.567),
        ),
        profile_run_ms=ms(345.678), latency_ms=ms(456.789),
    )


def test_the_banner_is_the_first_line_and_names_the_engine() -> None:
    profile = _profile()
    for text in (render_markdown(profile), render_html(profile)):
        first = text[text.index("Profile of"):].splitlines()[0]
        assert "NATIVE engine" in first and "tiny" in first and "DuckDB " in first
    html = render_html(profile)
    assert html.startswith("<!doctype html>")
    assert "<h1>Profile of &#x27;tiny&#x27;" in html  # the banner is the document's first text after the title
    fallback = dataclasses.replace(profile, identity=dataclasses.replace(
        profile.identity, engine=dataclasses.replace(profile.identity.engine, mode="fallback")))
    assert "FALLBACK engine" in render_markdown(fallback).splitlines()[0]


def test_sections_are_in_the_plan_order() -> None:
    markdown = render_markdown(_profile())
    positions = [markdown.index(s) for s in SECTIONS]
    assert positions == sorted(positions)
    html = render_html(_profile())
    assert [html.index(f"<h2>{s[3:]}</h2>") for s in SECTIONS] == sorted(html.index(f"<h2>{s[3:]}</h2>") for s in SECTIONS)


def test_every_text_is_escaped_and_the_file_is_self_contained() -> None:
    html = render_html(_profile())
    assert "&lt;b&gt; &amp; &quot;x&quot; &lt;/script&gt;" in html
    assert "<b>" not in html and "</script>" not in html
    assert "<script" not in html and "<style" not in html and "<link" not in html
    assert "<details><summary>" in html and "</summary><pre>" in html
    # the statement's own text is data too
    assert ("<pre>" + __import__("html").escape((_profile().sql or "")[:40])) in html


def test_every_figure_shows_its_status_and_equals_the_artifact() -> None:
    """AC3: every metric of the artifact appears in the report with its status
    label; the report carries no figure the artifact does not."""
    profile = _profile()
    markdown, html = render_reports(profile)
    metrics = list(profile.iter_metrics())
    assert len(metrics) > 60
    for _, metric in metrics:
        text = figure(metric)
        assert text in markdown, (text, metric)
        assert __import__("html").escape(text) in html, text
        if metric.status != "unavailable":
            assert f"({metric.status})" in text
    assert TIMING_NOTE in markdown and TIMING_NOTE.count("thread") >= 1
    # the same text from the artifact file
    again = Profile.from_dict(json.loads(json.dumps(profile.to_dict(), sort_keys=True)))
    assert render_reports(again) == (markdown, html)


def test_wall_time_appears_only_in_the_stage_table() -> None:
    """INV-4: the execution timings occur before '## Input sizes' and nowhere after."""
    profile = _profile()
    markdown = render_markdown(profile)
    html = render_html(profile)
    cut = markdown.index("## Input sizes")
    stages = profile.stages
    for metric in (stages.execute_ms.median, stages.execute_ms.max, stages.profile_run_ms, stages.latency_ms,
                   stages.execute_ms.samples[0]):
        text = figure(metric)
        assert text in markdown[:cut], text
        assert text not in markdown[cut:], text
        assert __import__("html").escape(text) not in html[html.index("<h2>Input sizes</h2>"):], text
    definitions = markdown[markdown.index("## Definitions and attribution"):markdown.index("## CTE SQL")]
    assert "wall time" not in definitions.replace("never wall time", "")
    assert "thread-summed cpu_time" in definitions


def test_a_python_only_macro_is_not_shown_as_python_execution() -> None:
    profile = _profile()
    markdown = render_markdown(profile)
    rows = {b.name: report.backend_label(b) for b in profile.function_backends}
    assert rows["py_udf_x"] == PYTHON_UDF and rows["a_macro_x"] == PYTHON_MACRO
    assert "no Python at run time" in markdown
    assert not re.search(r"\| a_macro_x \| python_only \| Python UDF \|", markdown)


def test_unavailable_figures_say_why_and_are_never_zero() -> None:
    profile = _profile()
    offline = dataclasses.replace(profile, sql=None, ctes=[], definitions=[])
    markdown = render_markdown(offline)
    assert "unavailable (" in markdown
    assert "None" not in markdown.replace("None)", "")


def test_a_measured_share_is_never_printed_as_zero() -> None:
    """REV-002: a measured non-zero share below the print resolution reads ``<0.001 %``."""
    assert figure(Metric(1e-6, MEASURED, "x", unit="share")) == "<0.001 % (measured)"
    assert figure(Metric(0.0, MEASURED, "x", unit="share")) == "0 % (measured)"
    assert figure(Metric(1e-9, MEASURED, "x", unit="share")) == "<0.001 % (measured)"
    assert figure(Metric(0.005, MEASURED, "x", unit="share")) == "0.5 % (measured)"


def _in(markdown: str, page: str, text: str) -> bool:
    """A sentence is in both renderers (HTML escapes its quotes)."""
    return text in markdown and __import__("html").escape(text) in page


def _in(markdown: str, page: str, text: str) -> bool:
    """A sentence is in both renderers (HTML escapes its quotes)."""
    return text in markdown and __import__("html").escape(text) in page


def _as_engine(profile: Profile, mode: str) -> Profile:
    document = profile.to_dict()
    document["identity"]["engine"]["mode"] = mode
    return Profile.from_dict(json.loads(json.dumps(document)))


def test_a_fallback_profile_does_not_say_native_code_runs_a_function() -> None:
    """PR124-R06 (supersedes deviation 5's blanket sentence, which said every function runs in
    Python on a fallback engine - false for DuckDB built-ins): the artifact's ``backend`` class
    keeps what the bundles PROVIDE, the report's "what runs" prints each row's ``execution``."""
    native = _as_engine(_profile(), "native")
    fallback = _as_engine(_profile(), "fallback")
    both = [b for b in native.function_backends if b.backend == "native_or_builtin"]
    assert both, "the profile must name a function with a C++ and a Python implementation"
    unchanged = [report.backend_label(b) for b in both]
    assert [b.backend for b in fallback.function_backends] == [b.backend for b in native.function_backends]
    # the class is not relabelled: backend_label() alone still names what the bundles provide
    assert [report.backend_label(b) for b in fallback.function_backends if b.backend == "native_or_builtin"] == unchanged
    # as the capture gives them on the fallback engine: a bundle-only function runs the Python implementation
    fallback = dataclasses.replace(fallback, function_backends=[
        dataclasses.replace(b, execution=Metric(report.FALLBACK_ROW, MEASURED, "test")) if b in both else b
        for b in fallback.function_backends])
    markdown, page = render_markdown(fallback), render_html(fallback)
    for text in (markdown, page):
        for row in both:
            # the function's own row carries the fallback text, in both renderers
            assert any(row.name in line and report.FALLBACK_ROW in line for line in text.splitlines()), (row.name, text[:200])
        assert "In a fallback profile every function runs in Python" not in text
        assert "native C++ or DuckDB builtin" not in text
    assert _in(markdown, page, report.FALLBACK_NOTE)
    # a native profile reads as before
    for text in (render_markdown(native), render_html(native)):
        assert "run by the Python fallback" not in text and "In a fallback profile" not in text
        assert all(any(row.name in line and "C++ extension function" in line for line in text.splitlines()) for row in both)


def test_the_report_names_the_last_cte_whose_figures_include_the_main_query() -> None:
    """REV-004 (disclosed, not computed differently): on a DuckDB 1.5 plan the final projection
    sits under the last CTE node. The limitation says so in its own sentence, and next to the
    definitions table the report names that CTE; on another shape it does not."""
    profile = _profile()
    limitations = " ".join(profile.limitations)
    sentence = ("On DuckDB 1.5 the plan puts the final projection (the main query) under the LAST CTE node, "
                "so that CTE's cpu figures include it")
    assert sentence in limitations and "upper bound" in limitations
    last = profile.ctes[-1].name
    for text, quoted in ((render_markdown(profile), f"'{last}'"), (render_html(profile), html.escape(f"'{last}'"))):
        section = text[text.index("Definitions and attribution"):text.index("CTE SQL")]
        if profile.operators.shape == "duckdb-1.5":
            assert quoted in section and "include the final projection" in section
            assert "read them as an upper bound" in section
        else:
            assert "include the final projection" not in section
    # a profile without a plan names no CTE
    document = profile.to_dict()
    document["operators"]["shape"] = None
    document["ctes"] = []
    without = Profile.from_dict(json.loads(json.dumps(document)))
    for text in (render_markdown(without), render_html(without)):
        section = text[text.index("Definitions and attribution"):text.index("CTE SQL")]
        assert "include the final projection" not in section
