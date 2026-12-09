"""v0.0.29 QA wave 2, Domain 6 — ingestion parity between the loader and the file adapter.

``QA-D06-001`` the SAME document attributed a DIFFERENT patient through the two ingestion
modes. ``FHIRDataLoader._extract_patient_ref`` split on ``/`` and dropped empty segments, so
``Patient/p1/``, ``/Patient/p1``, ``Patient//p1`` and ``urn:uuid:`` all attributed a patient,
while ``FileSystemSource._raw_fhir_patient_ref_sql`` matches anchored regexes and answers NULL;
a list-form ``patient: [Patient/p2/, Patient/p3]`` picked p2 through one mode and p3 through
the other. FHIR R4 ``references.html`` §2.3.0.2 publishes the reference grammar — one type
segment, one id, optional ``/_history/{vid}``: no empty segment, no trailing slash — so the
LOADER is the one that was wrong. These tests hold the two modes to ONE answer per form.

``QA-D06-002`` a non-UTF-8 NDJSON file escaped as a raw ``UnicodeDecodeError`` with no path and
no line, while ``load_file`` wrapped the identical bytes as ``Invalid FHIR JSON in <path>``.

``QA-D06-003`` ``load_bundle`` collapsed a present-but-falsy non-list ``Bundle.entry``
(``{}``, ``""``, ``0``, ``false``) to the empty list before the ``isinstance`` guard, so a
malformed bundle loaded 0 rows cleanly while the truthy non-list raised.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

import duckdb
import pytest

from fhir4ds.cql.loader import FHIRDataLoader
from fhir4ds.sources.filesystem import FileSystemSource

#: (reference, the patient id the FHIR R4 grammar names — or None when it names nobody).
#: Every form is measured through BOTH ingestion modes; the two must agree with this table.
REFERENCE_FORMS = [
    ("Patient/p1", "p1"),
    ("Patient/p1/_history/9", "p1"),
    ("https://h/fhir/Patient/p2", "p2"),
    ("https://h/fhir/Patient/p2/_history/4", "p2"),
    ("urn:uuid:uu1", "uu1"),
    # The forms the loader used to accept and the grammar rejects:
    ("Patient/p1/", None),
    ("/Patient/p1", None),
    ("Patient//p1", None),
    ("https://h/fhir/Patient/p2/", None),
    ("https://h/fhir/Patient/p2/_history/4/", None),
    ("urn:uuid:", None),
    # ... and the forms both already refused (the controls):
    ("Group/g7", None),
    ("p1", None),
    (" Patient/p1", None),
    ("#contained-1", None),
]


def _connection() -> duckdb.DuckDBPyConnection:
    return duckdb.connect(":memory:", config={"allow_unsigned_extensions": True})


def _condition(identifier: str, reference: str) -> dict:
    return {"resourceType": "Condition", "id": identifier,
            "subject": {"reference": reference}}


def _load_through_the_loader(resources: list[dict]) -> dict[str, str | None]:
    con = _connection()
    FHIRDataLoader(con)
    loader = FHIRDataLoader(con)
    for resource in resources:
        loader.load_resource(resource)
    return dict(con.execute("SELECT id, patient_ref FROM resources").fetchall())


def _mount_through_the_adapter(resources: list[dict]) -> dict[str, str | None]:
    with tempfile.TemporaryDirectory() as tmpdir:
        path = os.path.join(tmpdir, "raw.ndjson")
        with open(path, "w", encoding="utf-8") as handle:
            for resource in resources:
                handle.write(json.dumps(resource) + "\n")
        con = _connection()
        FileSystemSource(path, format="ndjson").register(con)
        return dict(con.execute("SELECT id, patient_ref FROM resources").fetchall())


class TestTheTwoIngestionModesAttributeTheSamePatient:
    """QA-D06-001: one document, one patient_ref — whichever way it is ingested."""

    def test_every_reference_form_attributes_the_grammar_answer(self):
        resources = [
            _condition(f"c{index:02d}", reference)
            for index, (reference, _) in enumerate(REFERENCE_FORMS)
        ]
        expected = {
            f"c{index:02d}": patient
            for index, (_, patient) in enumerate(REFERENCE_FORMS)
        }
        assert _load_through_the_loader(resources) == expected
        assert _mount_through_the_adapter(resources) == expected

    def test_the_two_modes_agree(self):
        resources = [
            _condition(f"c{index:02d}", reference)
            for index, (reference, _) in enumerate(REFERENCE_FORMS)
        ]
        assert _load_through_the_loader(resources) == _mount_through_the_adapter(resources)

    def test_a_list_form_attributes_the_same_patient_in_both_modes(self):
        """The list form is where the divergence attributed a DIFFERENT patient."""
        appointment = {
            "resourceType": "Appointment", "id": "a1", "status": "booked",
            "patient": [
                {"reference": "Patient/p2/"},   # malformed: skipped by both
                {"reference": "Patient/p3"},
            ],
        }
        loader_answer = _load_through_the_loader([appointment])
        adapter_answer = _mount_through_the_adapter([appointment])
        assert loader_answer == {"a1": "p3"}
        assert adapter_answer == loader_answer

    def test_the_pinned_doctrine_still_holds(self):
        """The rest of the patient-identity contract must survive the tightening."""
        resources = [
            {"resourceType": "Patient", "id": "px1"},
            _condition("c-urn", "urn:uuid:7f9c4d2a"),
            _condition("c-vers", "Patient/p9/_history/4"),
            {"resourceType": "Task", "id": "t1", "status": "requested",
             "for": {"reference": "Patient/p10"}},
            {"resourceType": "Encounter", "id": "e1",
             "subject": {"reference": "Group/g7"}},
        ]
        expected = {"px1": "px1", "c-urn": "7f9c4d2a", "c-vers": "p9",
                    "t1": "p10", "e1": None}
        assert _load_through_the_loader(resources) == expected
        assert _mount_through_the_adapter(resources) == expected


class TestNonUtf8NdjsonIsAttributed:
    """QA-D06-002: the wrapper must name the file, like ``load_file`` does."""

    @staticmethod
    def _write_windows1252(tmp_path: Path) -> Path:
        path = tmp_path / "latin1.ndjson"
        payload = json.dumps(_condition("c1", "Patient/p1")) + "\n"
        path.write_bytes((payload + '{"resourceType": "Patient", "id": "p\xe9"}\n')
                         .encode("windows-1252"))
        return path

    def test_strict_load_names_the_path(self, tmp_path):
        path = self._write_windows1252(tmp_path)
        con = _connection()
        with pytest.raises(ValueError) as raised:
            FHIRDataLoader(con).load_ndjson(path)
        message = str(raised.value)
        assert "Invalid FHIR JSON" in message, message
        assert str(path) in message, message
        assert "utf-8" in message.lower(), message

    def test_non_strict_load_attributes_it_too(self, tmp_path):
        """A decode failure cannot be skipped line-by-line: the reader is dead."""
        path = self._write_windows1252(tmp_path)
        con = _connection()
        with pytest.raises(ValueError) as raised:
            FHIRDataLoader(con).load_ndjson(path, strict=False)
        assert str(path) in str(raised.value)

    def test_load_file_keeps_its_attribution(self, tmp_path):
        """The control: load_file already wrapped these bytes."""
        path = self._write_windows1252(tmp_path)
        with pytest.raises(ValueError) as raised:
            FHIRDataLoader(_connection()).load_file(path)
        assert str(path) in str(raised.value)


class TestABundleEntryMustBeAList:
    """QA-D06-003: a present-but-falsy non-list entry is still a malformed bundle."""

    @pytest.mark.parametrize("entry", [{}, "", 0, False])
    def test_a_falsy_non_list_entry_is_rejected(self, entry):
        bundle = {"resourceType": "Bundle", "type": "collection", "entry": entry}
        loader = FHIRDataLoader(_connection())
        with pytest.raises(TypeError) as raised:
            loader.load_bundle(bundle)
        assert "entry" in str(raised.value)
        assert loader.count() == 0

    @pytest.mark.parametrize("entry", [{"resource": {"resourceType": "Patient", "id": "p1"}}, 7])
    def test_a_truthy_non_list_entry_is_rejected(self, entry):
        """The control: this branch already raised."""
        bundle = {"resourceType": "Bundle", "type": "collection", "entry": entry}
        loader = FHIRDataLoader(_connection())
        with pytest.raises(TypeError):
            loader.load_bundle(bundle)

    def test_an_absent_entry_is_still_an_empty_bundle(self):
        """`entry` is 0..*: absent (or an explicit null) is a legal empty bundle."""
        loader = FHIRDataLoader(_connection())
        assert loader.load_bundle({"resourceType": "Bundle", "type": "collection"}) == 0
        assert loader.load_bundle(
            {"resourceType": "Bundle", "type": "collection", "entry": None}
        ) == 0
        assert loader.load_bundle(
            {"resourceType": "Bundle", "type": "collection", "entry": []}
        ) == 0
