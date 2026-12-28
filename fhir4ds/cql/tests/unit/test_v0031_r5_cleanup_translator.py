"""R5-CLEANUP (v0.0.31): the best-effort `referenced_definitions` collector
names a fault it swallows (QA-D08-008)."""
from __future__ import annotations

import logging
import warnings

import duckdb

from fhir4ds.cql.parser import parse_cql
from fhir4ds.cql.translator.translator import CQLToSQLTranslator

LIBRARY = """library Main version '1.0.0'
using FHIR version '4.0.1'
context Patient
define "Encs": [Encounter] E where E.status = 'finished'
define "NumEnc": Count("Encs")
define "InNum": "NumEnc" >= 2
"""
LOGGER = "fhir4ds.cql.translator.translator"


def _translate(translator):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        translator.translate_library(parse_cql(LIBRARY))


def _translator():
    return CQLToSQLTranslator(connection=duckdb.connect(), library_loader=lambda *a: None)


def test_referenced_definitions_are_collected_without_fault():
    translator = _translator()
    _translate(translator)
    assert translator._context.definition_meta["InNum"].referenced_definitions == ["NumEnc"]


def test_a_fault_in_the_collector_is_logged_with_the_definition_name(caplog, monkeypatch):
    translator = _translator()
    _translate(translator)
    real = translator._context.definition_meta

    class BrokenLookup(dict):
        def __contains__(self, key):
            raise RuntimeError("injected fault: definition metadata lookup failed")

    monkeypatch.setattr(translator._context, "definition_meta", BrokenLookup(real))
    with caplog.at_level(logging.WARNING, logger=LOGGER):
        _translate(translator)

    assert translator._context.definition_meta["InNum"].referenced_definitions == []
    messages = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    assert any("InNum" in m and "RuntimeError" in m for m in messages), messages
