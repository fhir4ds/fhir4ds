"""PR124-R01 (PART 2) at the compare API: the inputs that ran decide, not the results.

The CLI paths are in ``fhir4ds/cli/tests/test_profile_cli_r01_compare.py``; here each case is
one difference only, on otherwise identical captures, and the results are made EQUAL on
purpose (the same rows), so a refusal can only come from the input identity.
"""

from __future__ import annotations

import dataclasses
import functools

import duckdb
import pytest

from fhir4ds.profile import bindings
from fhir4ds.profile.capture import InputSources, capture_profile
from fhir4ds.profile.compare import EXIT_OK, EXIT_REFUSED, compare_profiles, render_markdown
from fhir4ds.profile.schema import (
    INPUT_IDENTITY_ABSENT,
    MEASURED,
    FailureInfo,
    Profile,
    TerminologyIdentity,
    unavailable,
)

from .test_capture import TRIVIAL_CQL
from .test_pr124_r01_input_identity import IDENTITY, MAIN_WITH_INCLUDE, OTHER_V1

OTHER_COMMENTED = OTHER_V1.rstrip("\n") + " // a comment\n"


def _capture(connection, **overrides) -> Profile:
    arguments: dict[str, object] = {
        "identity": IDENTITY, "cql_text": TRIVIAL_CQL, "library_loader": None,
        "populations": {"IP": "IP"}, "patient_ids": ["p1"], "repeats": 1,
        "input_sources": InputSources("resources", "terminology", [], None),
    }
    arguments.update(overrides)
    return functools.partial(capture_profile, connection, **arguments)()


def _compare(before: Profile, after: Profile):
    return compare_profiles(before, after, classify=bindings.classify_results, verify_field=bindings.verify_identity_field)


@pytest.fixture
def connection() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(config={"allow_unsigned_extensions": True})
    con.execute("CREATE TABLE resources(patient_ref VARCHAR, resourceType VARCHAR, resource VARCHAR, id VARCHAR)")
    con.execute("INSERT INTO resources VALUES ('p1', 'Patient', '{}', 'p1')")
    con.execute("CREATE TABLE terminology(valueset_url VARCHAR, system VARCHAR, code VARCHAR)")
    return con


def test_another_patient_scope_alone_refuses_naming_it(connection) -> None:
    first = _capture(connection, patient_ids=["p1"])
    second = _capture(connection, patient_ids=["p2", "p1"])
    assert first.results.content == second.results.content  # the results coincide
    comparison = _compare(first, second)
    assert comparison.exit_code == EXIT_REFUSED and comparison.equivalence is None and comparison.costs is None
    assert [r.field for r in comparison.input_refusals] == ["input_identity.patient_scope"]
    assert comparison.refusal is comparison.input_refusals[0]
    markdown = render_markdown(comparison)
    assert "**REFUSED (input_identity.patient_scope)**" in markdown and "results" not in markdown


def test_a_library_text_that_differs_by_an_alias_is_refused_by_that_alias(connection) -> None:
    def loader(text: str):
        return lambda alias, version=None: text if alias == "Other" else None

    arguments: dict[str, object] = {"cql_text": MAIN_WITH_INCLUDE, "library_loader": loader(OTHER_V1)}
    first = _capture(connection, **arguments)
    assert _compare(first, _capture(connection, **arguments)).exit_code == EXIT_OK
    commented = _capture(connection, **{**arguments, "library_loader": loader(OTHER_COMMENTED)})
    refused = _compare(first, commented)
    assert refused.exit_code == EXIT_REFUSED
    assert [r.field for r in refused.input_refusals] == ["input_identity.libraries Other"]
    # an alias one profile never loaded is a difference too, named the same way
    alone = dataclasses.replace(first, identity=dataclasses.replace(
        first.identity, input_identity=dataclasses.replace(first.identity.input_identity, libraries=first.identity.input_identity.libraries[:1])
    ))
    missing = _compare(first, alone)
    assert [r.field for r in missing.input_refusals] == ["input_identity.libraries Other"]
    assert missing.input_refusals[0].after == "not in this profile"
    # the same texts listed in another order are the same input
    reordered = dataclasses.replace(first, identity=dataclasses.replace(
        first.identity, input_identity=dataclasses.replace(first.identity.input_identity, libraries=first.identity.input_identity.libraries[::-1])
    ))
    assert _compare(first, reordered).input_refusals == []


def test_the_relation_name_is_shown_not_compared_and_rows_may_come_in_any_order(connection) -> None:
    connection.execute("CREATE VIEW v AS SELECT * FROM resources")
    table = _capture(connection)
    view = _capture(connection, input_sources=InputSources("v", "terminology", [], None))
    relation = view.identity.input_identity.source_relation.relation
    assert relation.value is not None and relation.value.startswith("view ")
    comparison = _compare(table, view)
    assert comparison.exit_code == EXIT_OK and comparison.inputs_unverified is False
    connection.execute("INSERT INTO resources VALUES ('p2', 'Patient', '{}', 'p2')")
    changed = _capture(connection)
    refused = _compare(table, changed)
    assert [r.field for r in refused.input_refusals] == ["input_identity.source_relation"]
    assert "1 row" in refused.input_refusals[0].before and "2 rows" in refused.input_refusals[0].after


def test_the_input_refusal_comes_before_the_not_comparable_step(connection) -> None:
    """A FAILED capture whose patient scope also differs: the input is answered (exit 2), not
    "not comparable" (exit 1) - the inputs are checked before anything about the captures."""
    first = _capture(connection)
    # a FAILED capture as the loader accepts it (PR124-R2-004: `complete` beside an execute error is refused)
    document = _capture(connection, patient_ids=["p2"]).to_dict()
    document["error"] = dataclasses.asdict(FailureInfo("execute", "IOException", "later"))
    document["stages"]["execute_ms"]["completion"] = "incomplete"
    document["stages"]["execute_prepared_ms"]["completion"] = "not run"
    failed = Profile.from_dict(document)
    assert failed.error is not None
    assert _compare(first, first).exit_code == EXIT_OK
    comparison = _compare(first, failed)
    assert comparison.exit_code == EXIT_REFUSED and comparison.not_comparable is None
    assert [r.field for r in comparison.input_refusals] == ["input_identity.patient_scope"]


def test_an_absent_block_is_unverified_on_every_field_never_a_refusal(connection) -> None:
    current = _capture(connection)
    document = current.to_dict()
    del document["identity"]["input_identity"]
    legacy = Profile.from_dict(document)
    comparison = _compare(current, legacy)
    assert comparison.exit_code == EXIT_OK and comparison.inputs_unverified is True
    assert [w.field for w in comparison.input_warnings] == [
        "input_identity.source_relation", "input_identity.terminology", "input_identity.patient_scope",
        "input_identity.libraries", "input_identity.fixture",
    ]
    assert comparison.warnings == []  # the engine and setting list is not mixed with the inputs
    assert "inputs unverified" in render_markdown(comparison)
    assert legacy.identity.input_identity.source_relation.content_sha256.reason == INPUT_IDENTITY_ABSENT


def test_a_fixture_that_does_not_exist_for_a_snapshot_is_not_an_unverified_input(connection) -> None:
    """``fixture`` is ``unavailable`` ("not a suite fixture") on both sides of two snapshot
    captures: that is the input not existing, not a figure nobody took."""
    first = _capture(connection)
    assert first.identity.input_identity.fixture.status == "unavailable"
    comparison = _compare(first, _capture(connection))
    assert comparison.exit_code == EXIT_OK and comparison.input_warnings == [] and comparison.inputs_unverified is False
    assert comparison.costs is not None
    # the same reason on one side only (a suite capture against a snapshot one) is unverified
    suite = dataclasses.replace(first, identity=dataclasses.replace(
        first.identity, input_identity=dataclasses.replace(first.identity.input_identity, fixture=dataclasses.replace(
            first.identity.input_identity.fixture, status=MEASURED, value="f" * 64, reason=None))
    ))
    unverified = _compare(first, suite)
    assert unverified.exit_code == EXIT_OK and unverified.inputs_unverified is True
    assert [w.field for w in unverified.input_warnings] == ["input_identity.fixture"]


def test_two_unavailable_for_a_fingerprint_failure_are_unverified(connection) -> None:
    """Only a reason that says the input does not exist is skipped; a fingerprint that failed
    on both sides is unverified, whatever the two reasons have in common."""
    first = _capture(connection)
    broken = dataclasses.replace(first, identity=dataclasses.replace(
        first.identity, input_identity=dataclasses.replace(first.identity.input_identity, terminology=TerminologyIdentity(
            *([unavailable("fingerprint failed: no such table", "none")] * 4))
        )
    ))
    comparison = _compare(broken, broken)
    assert comparison.exit_code == EXIT_OK and comparison.inputs_unverified is True
    assert [w.field for w in comparison.input_warnings] == ["input_identity.terminology"]
    assert comparison.input_refusals == []  # nothing is known to differ: never a refusal
