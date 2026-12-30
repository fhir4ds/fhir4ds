"""Listing tests (plan §5.5 "The listing", §8): every requirement and every gap
of a contract appears; deterministic; hostile values are escaped."""

from __future__ import annotations

import re
import typing as _t

import pytest

from fhir4ds.workload import render_listing
from fhir4ds.workload.listing import LISTING_FORMATS
from fhir4ds.workload.tests.test_extract_workload_contract import extract

MEASURE = '''
define "Visits": [Encounter: type in "Office Visit"] E where E.status = 'finished'
define "Done": exists "Visits"
define "Chosen": case when "Done" then Tuple { a: 1 } else Tuple { a: 2 } end
define "IP": "Done"
define "Numerator": "IP" and (Patient.active is not null)
'''

POPULATIONS = {"Initial Population": "IP", "Numerator": "Numerator"}


def plain(text: str) -> str:
    """The text as a Markdown renderer shows it (the renderer escapes markup characters)."""
    return text.replace("\\", "")


def contract(**kw: _t.Any) -> _t.Any:
    defaults: dict[str, _t.Any] = {"kind": "measure", "populations": POPULATIONS}
    defaults.update(kw)
    return extract(MEASURE, **defaults)


def test_listing_has_one_section_per_population_and_lists_every_requirement_and_gap():
    text = render_listing(contract())
    assert text.startswith("# Workload requirements: org.example:test\n")
    headings = re.findall(r"^## (.+)$", text, flags=re.M)
    assert headings[:2] == ["Initial Population", "Numerator"]
    # every requirement appears under each population that reaches it
    for requirement in contract().requirements:
        # one line per dependency path's section (a definition no population
        # reaches adds the closing section)
        sections = {d.population or "Not reached from any population" for d in requirement.dependency}
        assert text.count(f"requirement `{requirement.id}`") == len(sections), requirement
    for gap in contract().gaps:
        assert f"gap `{gap.id}`" in text
    # the tuple / case gap is written where the author wrote it, under the requirement's section
    assert "**not carried** — TupleExpression at " in plain(text)  # the tuple the author wrote
    assert "unsupported_expression (gap `" in plain(text)
    # one-line description carries kind, resource type, terminology with URL, path, predicate
    status = next(r for r in contract().requirements if r.kind.value == "predicate"
                  and r.element_path == "status")
    lines = text.splitlines()
    line = lines[next(i for i, item in enumerate(lines) if f"requirement `{status.id}`" in item) - 1]
    assert line.startswith("- predicate Encounter · element status · predicate status: = 'finished' (string)")
    assert "'finished'" in line
    terminology = next(r for r in contract().requirements if r.kind.value == "terminology")
    assert terminology.terminology.url == "http://x/vs-office"
    assert 'valueset "Office Visit" (http://x/vs-office)' in text
    # dependency path names the definition and the function chain
    assert "reached from Main.\"IP\"" in text


def test_listing_counts_equal_the_contract_for_a_single_section():
    c = contract(populations=None)  # plain library: one section per definition
    text = render_listing(c)
    for requirement in c.requirements:
        definitions = {(d.library, d.definition) for d in requirement.dependency}
        assert text.count(f"requirement `{requirement.id}`") == len(definitions)
    gap_lines = re.findall(r"\(gap `([0-9a-f]+)`\)", text)
    assert len(gap_lines) == len(c.gaps) and set(gap_lines) == {g.id for g in c.gaps}
    assert text.count("requirement `") >= len(c.requirements)


def test_unreached_requirements_have_their_own_section_in_a_measure():
    c = extract('define "Unused": [Task] T\n      define "IP": Patient.active is not null',
                kind="measure", populations={"Initial Population": "IP"})
    text = render_listing(c)
    assert "## Not reached from any population" in text
    task = next(r for r in c.requirements if r.resource_type == "Task")
    section = text.split("## Not reached from any population")[1]
    assert f"requirement `{task.id}`" in section


def test_listing_is_deterministic_and_every_format_is_known():
    c = contract()
    assert render_listing(c) == render_listing(c)
    assert render_listing(c, format="markdown") == render_listing(c)
    assert LISTING_FORMATS == ("markdown", "html")
    with pytest.raises(ValueError, match="unknown listing format"):
        render_listing(c, format="pdf")


def test_hostile_values_cannot_inject_markup():
    hostile = "x <script>alert(1)</script> `*_|[a](b)"
    c = extract(
        f'valueset "<script>alert(1)</script>": \'http://x/evil<{hostile}>\'\n'
        f'define "IP": [Encounter: type in "<script>alert(1)</script>"] E where E.status = \'{hostile}\'\n'
        'define "Done": exists "IP"',
        kind="measure", populations={"Initial Population": "Done"},
    )
    markdown = render_listing(c)
    assert "<script>" not in markdown  # every < is escaped
    assert "\\<script\\>alert(1)\\</script\\>" in markdown
    page = render_listing(c, format="html")
    assert "<script>" not in page
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in page
    assert "a](b)" not in markdown


def test_unknown_element_gap_is_written_under_its_section():
    c = extract('define "IP": Patient.race.text is not null', kind="measure",
                populations={"Initial Population": "IP"})
    text = render_listing(c)
    assert "unknown_element" in plain(text)
    for gap in c.gaps:
        assert f"gap `{gap.id}`" in text
