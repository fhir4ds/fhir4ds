"""FHIR4-185: a library-loader failure must keep the evidence of what was raised.

The DQM harness saw `'Token' object is not subscriptable` twice (CMS871, CMS143) with no
way to learn WHERE: the translator kept only ``str(exc)`` of the loader failure and raised
without chaining it. These tests pin the two diagnostics that make the next occurrence
name the class and the frame. They are not a fix for the fault itself, which has not been
reproduced.
"""

import logging
import traceback

import pytest

from fhir4ds.cql import CQLToSQLTranslator
from fhir4ds.cql.errors import TranslationError
from fhir4ds.cql.tests.integration import helpers


def test_a_loader_failure_is_chained_as_the_cause_with_its_message_unchanged():
    def loader(name):
        raise TypeError(f"'Token' object is not subscriptable ({name})")

    translator = CQLToSQLTranslator(library_loader=loader)

    with pytest.raises(TranslationError) as raised:
        translator._load_required_library("hl7.fhir.uv.cql.FHIRHelpers", "FHIRHelpers")

    assert isinstance(raised.value.__cause__, TypeError)
    assert "'Token' object is not subscriptable" in str(raised.value.__cause__)
    # the message names every candidate that was tried, as before this change
    text = str(raised.value)
    assert text.startswith(
        "Failed to load included library 'hl7.fhir.uv.cql.FHIRHelpers' (alias 'FHIRHelpers'). "
        "Loader errors: "
    )
    assert "hl7.fhir.uv.cql.FHIRHelpers: 'Token' object is not subscriptable" in text
    assert "FHIRHelpers: 'Token' object is not subscriptable (FHIRHelpers)" in text


def test_the_chained_cause_carries_the_original_traceback():
    def inner():
        raise ValueError("the frame that matters")

    def loader(name):
        inner()

    translator = CQLToSQLTranslator(library_loader=loader)

    with pytest.raises(TranslationError) as raised:
        translator._load_required_library("Lib", "Lib")

    frames = traceback.extract_tb(raised.value.__cause__.__traceback__)
    assert [frame.name for frame in frames][-2:] == ["loader", "inner"]


def test_a_loader_that_answers_none_is_not_reported_with_a_cause():
    translator = CQLToSQLTranslator(library_loader=lambda name: None)

    with pytest.raises(TranslationError) as raised:
        translator._load_required_library("Lib", "Lib")

    assert "could not be loaded" in str(raised.value)
    assert raised.value.__cause__ is None


def test_the_harness_loader_logs_the_class_and_traceback_before_re_raising(
    tmp_path, monkeypatch, caplog
):
    (tmp_path / "FHIRHelpers.cql").write_text("library FHIRHelpers\n")
    boom = TypeError("'Token' object is not subscriptable")
    seen = {}

    def failing_parse(source):
        seen["source"] = source
        raise boom

    monkeypatch.setattr(helpers, "parse_cql", failing_parse)
    load = helpers.make_cql_library_loader(tmp_path)

    with caplog.at_level(logging.ERROR, logger=helpers.__name__):
        with pytest.raises(TypeError) as raised:
            load("FHIRHelpers")

    assert raised.value is boom
    assert seen["source"] == "library FHIRHelpers\n"  # the failure is not swallowed or short-circuited
    records = [record for record in caplog.records if record.name == helpers.__name__]
    assert len(records) == 1
    text = records[0].getMessage()
    assert "builtins.TypeError" in text  # type(exc).__module__ and its name
    assert "FHIRHelpers.cql" in text
    assert "Traceback (most recent call last)" in text
    assert "failing_parse" in text  # the frame that raised


def test_the_harness_loader_is_silent_when_the_parse_succeeds(tmp_path, caplog):
    (tmp_path / "FHIRHelpers.cql").write_text(
        "library FHIRHelpers\nusing FHIR\n\ncontext Patient\n\ndefine X: 1\n"
    )
    load = helpers.make_cql_library_loader(tmp_path)

    with caplog.at_level(logging.ERROR, logger=helpers.__name__):
        first = load("FHIRHelpers")
        second = load("FHIRHelpers")

    assert first is second  # still parsed once per loader
    assert [record for record in caplog.records if record.name == helpers.__name__] == []
