"""ARCH-006 (v0.0.31): one R4 id grammar for the loader and the raw-JSON adapter."""

from __future__ import annotations

import duckdb
import pytest

from fhir4ds.cql.loader.fhir_loader import _patient_id_from_reference
from fhir4ds.sources.filesystem import FileSystemSource
from fhir4ds.sources.grammar import R4_ID_PATTERN

_IDS = [
    "p1", "a.b-c_d"[:-2] + "d", "x" * 64, "x" * 65, "p\x01q", "p q", "", "p/q", "é",
]


@pytest.mark.parametrize("patient_id", _IDS)
def test_loader_and_sql_regex_agree_on_the_id_grammar(patient_id: str) -> None:
    con = duckdb.connect()
    try:
        sql_match = con.execute(
            "SELECT regexp_matches(?, '^Patient/(' || ? || ')$')",
            ["Patient/" + patient_id, R4_ID_PATTERN],
        ).fetchone()[0]
    finally:
        con.close()
    loader_match = _patient_id_from_reference("Patient/" + patient_id) is not None
    assert loader_match is sql_match, patient_id


def test_the_generated_sql_embeds_the_shared_pattern() -> None:
    source = FileSystemSource.__new__(FileSystemSource)
    sql = source._raw_fhir_patient_ref_sql("doc")
    assert "'^Patient/(" + R4_ID_PATTERN + ")$'" in sql
    assert "'^https?://.*/Patient/(" + R4_ID_PATTERN + ")/_history/[^/]+$'" in sql
    # The pattern is interpolated, so its braces reach SQL single: a quantifier.
    assert "({{" not in sql
