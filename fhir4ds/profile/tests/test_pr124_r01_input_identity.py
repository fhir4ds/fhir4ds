"""PR124-R01 (PART 1): ``identity.input_identity`` records what ACTUALLY ran.

The workload identity envelope names a file hash and a list of value-set URLs; it did not
say which physical relation the statement read nor what the loaded terminology contained,
so two captures of unequal inputs compared equal. This file pins the block at the capture
API: its digests, their order-insensitivity, the point each figure is taken, the labelling
of every value and the round trip. The CLI paths are in ``fhir4ds/cli/tests/
test_profile_cli_r01.py``. The compare RULES are in ``test_pr124_r01_compare_inputs.py``.
"""

from __future__ import annotations

import functools
import json

import duckdb
import pytest

from fhir4ds.profile.capture import (
    InputSources,
    capture_profile,
    fingerprint_relation,
    fingerprint_terminology,
)
from fhir4ds.profile.schema import (
    INPUT_IDENTITY_ABSENT,
    INPUT_IDENTITY_VERSION,
    MEASURED,
    UNAVAILABLE,
    Profile,
)
from fhir4ds.workload.identity import WorkloadIdentity

from .test_capture import TRIVIAL_CQL
from .test_schema import _profile_document, assert_every_number_is_labelled

IDENTITY = WorkloadIdentity(
    "tiny", "1", "h", {"kind": "named", "name": "tiny"}, (), {"IP": ("IP",)}, None
)
OTHER_V1 = "library Other version '1'\nusing FHIR\ncontext Patient\ndefine \"Active\": true\n"
OTHER_V2 = "library Other version '1'\nusing FHIR\ncontext Patient\ndefine \"Active\": false\n"
MAIN_WITH_INCLUDE = """library Main version '1'
using FHIR
include Other version '1' called O
context Patient
define "IP": O."Active"
"""


@pytest.fixture
def connection() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(config={"allow_unsigned_extensions": True})
    con.execute("CREATE TABLE resources(patient_ref VARCHAR, resourceType VARCHAR, resource VARCHAR, id VARCHAR)")
    con.execute("INSERT INTO resources VALUES ('p1', 'Patient', '{}', 'p1')")
    return con


def _capture(connection, **overrides) -> Profile:
    arguments: dict[str, object] = {
        "identity": IDENTITY, "cql_text": TRIVIAL_CQL, "library_loader": None,
        "populations": {"IP": "IP"}, "patient_ids": ["p1"], "repeats": 1,
        "input_sources": InputSources("resources", None, None, None),
    }
    arguments.update(overrides)
    return functools.partial(capture_profile, connection, **arguments)()


def _block(profile: Profile):
    return profile.identity.input_identity


# -- the fingerprint expressions ---------------------------------------------------------


def test_the_relation_fingerprint_is_order_insensitive_and_counts_rows(connection) -> None:
    connection.execute("CREATE TABLE ordered_a AS SELECT * FROM resources")
    connection.execute("CREATE TABLE ordered_b AS SELECT * FROM resources ORDER BY 1 DESC")
    a, b = fingerprint_relation(connection, "ordered_a"), fingerprint_relation(connection, "ordered_b")
    assert a[1].value == 1 and b[1].value == 1
    assert a[2].value == b[2].value
    assert all(metric.status == MEASURED for metric in a)
    assert 'table "memory"."main"."ordered_a"' in a[0].value
    connection.execute("INSERT INTO ordered_b VALUES ('p2', 'Patient', '{}', 'p2')")
    again = fingerprint_relation(connection, "ordered_b")
    assert again[1].value == 2 and again[2].value != a[2].value
    # the same rows in another relation: the content digest is about CONTENT, not the name
    connection.execute("CREATE TABLE ordered_c AS SELECT * FROM ordered_b ORDER BY 1")
    assert fingerprint_relation(connection, "ordered_c")[2].value == again[2].value


def test_two_tables_of_equal_size_with_a_duplicated_row_swapped_have_another_digest(connection) -> None:
    """PR124-R2-001: ``bit_xor(hash(row))`` cancels duplicated rows, so two DIFFERENT tables of
    the same row count compared "inputs identical". The fingerprint is multiplicity-sensitive:
    a table and its variant where one duplicated row is replaced by another (the first two rows
    in common) have different digests whatever the order of their rows."""
    connection.execute("CREATE TABLE fp_a AS SELECT * FROM resources")
    connection.execute("INSERT INTO fp_a VALUES ('p1', 'Patient', '{}', 'p1')")
    connection.execute("INSERT INTO fp_a VALUES ('o1', 'Observation', '{}', 'p1')")
    connection.execute("INSERT INTO fp_a VALUES ('o1', 'Observation', '{}', 'p1')")
    connection.execute("CREATE TABLE fp_b AS SELECT * FROM fp_a WHERE resourceType = 'Patient'")
    for _ in range(2):  # twice the same row: a duplicate that xor would cancel
        connection.execute("INSERT INTO fp_b VALUES ('x1', 'Observation', '{}', 'p1')")
    a, b = fingerprint_relation(connection, "fp_a"), fingerprint_relation(connection, "fp_b")
    assert a[1].value == b[1].value == 4  # same size
    assert a[2].value != b[2].value
    # a table doubled is not the table (every row an even multiplicity: xor was 0 for both)
    connection.execute("CREATE TABLE fp_c AS SELECT * FROM resources")
    connection.execute("INSERT INTO fp_c SELECT * FROM resources")
    assert fingerprint_relation(connection, "fp_c")[2].value != fingerprint_relation(connection, "resources")[2].value
    # order still does not matter
    connection.execute("CREATE TABLE fp_d AS SELECT * FROM fp_a ORDER BY 1 DESC")
    assert fingerprint_relation(connection, "fp_d")[2].value == a[2].value
    assert "sum" in a[2].source


def test_an_empty_relation_is_fingerprinted_not_refused(connection) -> None:
    connection.execute("CREATE TABLE empty_table AS SELECT * FROM resources WHERE false")
    relation, rows, digest = fingerprint_relation(connection, "empty_table")
    assert (rows.value, digest.status) == (0, MEASURED)


def test_a_relation_that_cannot_be_read_is_unavailable_with_the_reason(connection) -> None:
    for relation in (fingerprint_relation(connection, "no_such_table"), fingerprint_relation(connection, " ")):
        assert all(metric.status == UNAVAILABLE and metric.value is None for metric in relation), relation
        assert all(metric.reason for metric in relation)


def test_terminology_digest_members_order_and_url_order_do_not_matter(connection) -> None:
    def table(name: str, rows: list[tuple[str, str, str]]) -> None:
        connection.execute(f"CREATE TABLE {name}(valueset_url VARCHAR, system VARCHAR, code VARCHAR, display VARCHAR)")
        for row in rows:
            connection.execute(f"INSERT INTO {name} VALUES (?, ?, ?, NULL)", list(row))

    table("vs_a", [("http://test/vs1", "http://s", "A"), ("http://test/vs2", "http://s", "X"),
                   ("http://test/vs1", "http://s", "B"), ("http://test/vs1", "http://s", "A")])
    table("vs_b", [("http://test/vs1", "http://s", "B"), ("http://test/vs2", "http://s", "X"),
                   ("http://test/vs1", "http://s", "A")])
    a, b = fingerprint_terminology(connection, "vs_a", None), fingerprint_terminology(connection, "vs_b", None)
    assert a[1].value == 2 and a[2].value == 3  # value sets, DISTINCT members (the duplicate row counts once)
    assert a[3].value == b[3].value
    # a changed expansion under the same URL: reproduction B at the artifact level
    connection.execute("INSERT INTO vs_b VALUES ('http://test/vs1', 'http://s', 'C', NULL)")
    changed = fingerprint_terminology(connection, "vs_b", None)
    assert changed[3].value != a[3].value and changed[2].value == 4
    # a URL loaded with NO member is part of the digest, and is not the same as an unloaded one
    with_empty = fingerprint_terminology(connection, "vs_a", ["http://test/empty"])
    assert with_empty[1].value == 3 and with_empty[2].value == 3
    assert with_empty[3].value != a[3].value
    assert fingerprint_terminology(connection, "vs_a", []) [3].value == a[3].value


def test_terminology_without_a_table_is_unavailable_with_the_reason(connection) -> None:
    for metrics in (fingerprint_terminology(connection, None, None), fingerprint_terminology(connection, "nope", None)):
        assert all(metric.status == UNAVAILABLE and metric.reason for metric in metrics), metrics


# -- the block in the artifact -----------------------------------------------------------


def test_two_captures_of_unchanged_inputs_have_equal_blocks(connection) -> None:
    assert _block(_capture(connection)).to_dict() == _block(_capture(connection)).to_dict()


def test_every_value_is_labelled_and_the_block_round_trips(connection) -> None:
    profile = _capture(connection)
    assert assert_every_number_is_labelled(profile) > 0
    block = _block(profile)
    assert block.version == INPUT_IDENTITY_VERSION and block.method
    for metric in (block.patient_scope, block.fixture, *vars(block.source_relation).values(),
                   *vars(block.terminology).values(), block.libraries[0].sha256):
        assert metric.status in (MEASURED, UNAVAILABLE) and metric.source, metric
    assert block.fixture.status == UNAVAILABLE and "not a suite fixture" in block.fixture.reason
    again = Profile.from_dict(json.loads(json.dumps(profile.to_dict())))
    assert again == profile and again.identity.input_identity == block


def test_the_relation_and_the_patient_scope_are_taken_from_the_connection_and_the_arguments(
    connection,
) -> None:
    connection.execute("CREATE TABLE other_source AS SELECT * FROM resources")
    sources = InputSources("other_source", None, None, None)
    first = _block(_capture(connection, input_sources=sources))
    assert "other_source" in first.source_relation.relation.value and first.source_relation.row_count.value == 1
    assert _block(_capture(connection)).source_relation.content_sha256.value \
        == first.source_relation.content_sha256.value  # same content in another relation
    connection.execute("INSERT INTO other_source VALUES ('p2', 'Patient', '{}', 'p2')")
    grown = _block(_capture(connection, input_sources=sources, patient_ids=["p1", "p2"]))
    assert grown.source_relation.row_count.value == 2
    assert grown.source_relation.content_sha256.value != first.source_relation.content_sha256.value
    # a different patient scope is a different digest; the ORDER of the ids is not part of it
    assert grown.patient_scope.value != first.patient_scope.value
    assert _block(_capture(connection, input_sources=sources, patient_ids=["p2", "p1"])).patient_scope \
        == grown.patient_scope


def test_without_patient_ids_the_scope_is_unavailable(connection) -> None:
    scope = _block(_capture(connection, patient_ids=None)).patient_scope
    assert scope.status == UNAVAILABLE and "no patient_ids" in scope.reason


def test_without_input_sources_every_input_is_unavailable_with_the_reason(connection) -> None:
    block = _block(_capture(connection, input_sources=None))
    for metric in (block.source_relation.relation, block.source_relation.row_count,
                   block.source_relation.content_sha256, block.terminology.table,
                   block.terminology.content_sha256):
        assert metric.status == UNAVAILABLE and "no input sources" in metric.reason, metric
    assert block.fixture.status == UNAVAILABLE and block.fixture.reason.startswith("not a suite fixture")
    assert block.patient_scope.status == MEASURED  # taken from the arguments, not from the sources
    assert block.libraries[0].sha256.status == MEASURED


def test_a_changed_included_library_text_changes_its_entry(connection) -> None:
    def loader(text: str):
        return lambda alias, version=None: text if alias == "Other" else None

    def capture(text: str) -> list[dict[str, object]]:
        profile = _capture(connection, cql_text=MAIN_WITH_INCLUDE, populations={"IP": "IP"}, library_loader=loader(text))
        libraries = _block(profile).to_dict()["libraries"]
        assert isinstance(libraries, list) and all(isinstance(lib, dict) for lib in libraries), libraries
        return libraries

    def sha256(library: dict[str, object]) -> object:
        digest = library["sha256"]
        assert isinstance(digest, dict), digest
        return digest["value"]

    first = capture(OTHER_V1)
    assert [lib["alias"] for lib in first] == ["Main", "Other"], first
    assert first == capture(OTHER_V1)
    changed = capture(OTHER_V2)
    assert changed[0] == first[0] and sha256(changed[1]) != sha256(first[1])


def test_a_fixture_digest_covers_the_files_given(connection, tmp_path) -> None:
    (tmp_path / "a.cql").write_text("library A\n")
    (tmp_path / "cases.json").write_text("[]")
    files = [tmp_path / "a.cql", tmp_path / "cases.json"]
    first = _block(_capture(connection, input_sources=InputSources(None, None, None, files))).fixture
    assert first.status == MEASURED
    assert _block(_capture(connection, input_sources=InputSources(None, None, None, files[::-1]))).fixture == first
    (tmp_path / "cases.json").write_text("[1]")
    assert _block(_capture(connection, input_sources=InputSources(None, None, None, files))).fixture.value != first.value


def test_an_artifact_written_before_the_block_existed_loads_as_unverified() -> None:
    document = _profile_document()
    assert "input_identity" not in document["identity"]
    profile = Profile.from_dict(document)
    block = profile.identity.input_identity
    assert block.source_relation.content_sha256.reason == INPUT_IDENTITY_ABSENT
    assert block.libraries == [] and block.fixture.status == UNAVAILABLE
    assert Profile.from_dict(json.loads(json.dumps(profile.to_dict()))) == profile
