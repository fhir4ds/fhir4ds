"""PR124-R02: the capture refuses an identity that contradicts what it evaluates.

``capture_profile`` embeds the caller's ``WorkloadIdentity`` unchanged. Before this
fix nothing checked that the identity's ``populations`` / ``parameters`` agreed with
the arguments actually translated, so an artifact could say it profiles ``IP`` while
its rows are ``Other``'s, and ``compare`` verified the claim rather than the run.
"""

from __future__ import annotations

import copy
import dataclasses
import functools
import json

import duckdb
import pytest

from fhir4ds.profile import bindings
from fhir4ds.profile.capture import CaptureInputError, capture_profile
from fhir4ds.profile.compare import EXIT_REFUSED, compare_profiles
from fhir4ds.profile.schema import Profile, ProfileSchemaError
from fhir4ds.workload.identity import WorkloadIdentity

from .test_capture import TRIVIAL_CQL

OTHER_CQL = TRIVIAL_CQL + 'define "Other": false\n'
IDENTITY = WorkloadIdentity(
    "tiny", "1", "h", {"kind": "named", "name": "tiny"}, (), {"IP": ("IP",)}, None
)


@pytest.fixture(scope="module")
def connection() -> duckdb.DuckDBPyConnection:
    con = duckdb.connect(config={"allow_unsigned_extensions": True})
    con.execute("CREATE TABLE resources(patient_ref VARCHAR, resourceType VARCHAR, resource VARCHAR, id VARCHAR)")
    con.execute("INSERT INTO resources VALUES ('p1', 'Patient', '{}', 'p1')")
    return con


def _capture(connection, identity=IDENTITY, **overrides):
    from fhir4ds.profile.tests.test_capture import TRIVIAL_CQL as BASE

    arguments: dict[str, object] = {
        "identity": identity, "cql_text": BASE, "library_loader": None,
        "populations": {"IP": "IP"}, "patient_ids": ["p1"], "repeats": 1,
    }
    arguments.update(overrides)
    return functools.partial(capture_profile, connection, **arguments)()


def test_an_identity_naming_another_definition_than_the_one_evaluated_is_refused(connection) -> None:
    with pytest.raises(CaptureInputError) as caught:
        _capture(connection, cql_text=OTHER_CQL, populations={"IP": "Other"})
    message = str(caught.value)
    for part in ("IP", "identity", "'IP'", "argument", "Other"):
        assert part in message, message


def test_a_label_missing_from_the_identity_is_refused_by_name(connection) -> None:
    other_label = dataclasses.replace(IDENTITY, populations={"Denominator": ("IP",)})
    with pytest.raises(CaptureInputError, match="Denominator"):
        _capture(connection, identity=other_label)
    with pytest.raises(CaptureInputError, match="IP"):
        _capture(connection, identity=other_label)


def test_an_identity_without_populations_is_refused(connection) -> None:
    with pytest.raises(CaptureInputError, match="populations"):
        _capture(connection, identity=dataclasses.replace(IDENTITY, populations=None))


def test_an_identity_label_with_several_definitions_is_refused(connection) -> None:
    """The workload replay rule: one Boolean definition per label."""
    with pytest.raises(CaptureInputError, match="one definition"):
        _capture(connection, identity=dataclasses.replace(IDENTITY, populations={"IP": ("IP", "Other")}))


def test_other_identity_definitions_of_the_same_label_are_refused(connection) -> None:
    """Equal after the workload identity's own normalisation (a list of one name)."""
    identity = WorkloadIdentity.from_dict({
        "workload_id": "tiny", "workload_version": "1", "contract_hash": "h",
        "snapshot": {"kind": "named", "name": "tiny"}, "terminology": [],
        "populations": {"IP": ["IP"]},
    })
    profile = _capture(connection, identity=identity)
    assert profile.error is None


def test_a_parameter_that_disagrees_with_the_argument_is_refused_by_name(connection) -> None:
    identity = dataclasses.replace(IDENTITY, parameters={"Measurement Period": {"start": "2019-01-01", "end": "2019-12-31"}})
    with pytest.raises(CaptureInputError) as caught:
        _capture(connection, identity=identity, parameters={"Measurement Period": {"start": "2020-01-01", "end": "2020-12-31"}})
    message = str(caught.value)
    assert "Measurement Period" in message and "2019-01-01" in message and "2020-01-01" in message


def test_a_parameter_missing_on_one_side_is_refused(connection) -> None:
    identity = dataclasses.replace(IDENTITY, parameters={"Measurement Period": {"start": "2019-01-01", "end": "2019-12-31"}})
    with pytest.raises(CaptureInputError, match="Measurement Period"):
        _capture(connection, identity=identity, parameters=None)
    with pytest.raises(CaptureInputError, match="Measurement Period"):
        _capture(connection, parameters={"Measurement Period": {"start": "2019-01-01", "end": "2019-12-31"}})


def test_an_empty_and_a_none_parameter_set_are_equal_on_both_sides(connection) -> None:
    for identity_parameters, arguments in ((None, {}), ({}, None), (None, None)):
        identity = dataclasses.replace(IDENTITY, parameters=identity_parameters)
        profile = _capture(connection, identity=identity, parameters=arguments)
        assert profile.error is None
        assert profile.identity.run.parameters is None
        assert "parameters" not in profile.identity.workload
    assert "parameters" in IDENTITY.__dataclass_fields__


def test_parameters_equal_up_to_key_order_and_json_spelling(connection) -> None:
    identity = dataclasses.replace(IDENTITY, parameters={"A": {"start": "2019-01-01", "end": "2019-12-31"}, "B": 1})
    profile = _capture(connection, identity=identity, parameters={"B": 1, "A": {"end": "2019-12-31", "start": "2019-01-01"}})
    assert profile.error is None


def test_the_refusal_precedes_engine_registration(connection, monkeypatch: pytest.MonkeyPatch) -> None:
    """Before anything runs: the engine is not registered and not one statement is sent."""
    from fhir4ds.profile import capture as capture_module

    called: list[str] = []
    monkeypatch.setattr(capture_module.fhir4ds, "register", lambda con: called.append("register") or {})
    monkeypatch.setattr(capture_module, "_execute", lambda con, sql, parameters=None: called.append(sql))
    monkeypatch.setattr(capture_module.CQLToSQLTranslator, "translate_library_to_population_sql", lambda *a, **k: called.append("translate"))
    with pytest.raises(CaptureInputError):
        _capture(connection, cql_text=OTHER_CQL, populations={"IP": "Other"})
    assert called == []


def test_the_artifact_says_what_was_verified(connection) -> None:
    profile = _capture(connection)
    text = profile.identity.run.identity_verification
    assert "populations" in text and "parameters" in text
    assert "snapshot" in text and "contract_hash" in text and "caller" in text


@pytest.fixture(scope="module")
def good(connection) -> Profile:
    return _capture(connection)


def _document(profile: Profile) -> dict[str, object]:
    return json.loads(json.dumps(profile.to_dict(), sort_keys=True))


def test_the_loader_refuses_a_contradictory_populations_field_by_name(good: Profile) -> None:
    document = _document(good)
    document["identity"]["workload"]["populations"] = {"IP": ["Other"]}
    with pytest.raises(ProfileSchemaError) as caught:
        Profile.from_dict(document)
    assert "IP" in str(caught.value) and "Other" in str(caught.value) and "'IP'" in str(caught.value)
    document = _document(good)
    document["identity"]["workload"]["populations"] = None
    with pytest.raises(ProfileSchemaError, match="populations"):
        Profile.from_dict(document)
    document = _document(good)
    del document["identity"]["workload"]["populations"]
    with pytest.raises(ProfileSchemaError, match="populations"):
        Profile.from_dict(document)


def test_the_loader_refuses_a_contradictory_parameters_field_by_name(good: Profile) -> None:
    document = _document(good)
    document["identity"]["workload"]["parameters"] = {"Measurement Period": {"start": "2019", "end": "2019"}}
    with pytest.raises(ProfileSchemaError, match="Measurement Period"):
        Profile.from_dict(document)


def test_the_loader_reads_a_consistent_artifact(good: Profile) -> None:
    assert Profile.from_dict(_document(good)) == good


def test_compare_refuses_a_contradictory_artifact_and_claims_nothing(good: Profile) -> None:
    contradictory = copy.copy(good)
    workload = copy.deepcopy(good.identity.workload)
    workload["populations"] = {"IP": ["Other"]}
    object.__setattr__(contradictory, "identity", dataclasses.replace(good.identity, workload=workload))
    comparison = compare_profiles(good, contradictory, classify=bindings.classify_results, verify_field=bindings.verify_identity_field)
    assert comparison.exit_code == EXIT_REFUSED
    assert comparison.refusal is not None and comparison.refusal.field == "identity"
    assert "IP" in comparison.refusal.reason and comparison.costs is None
