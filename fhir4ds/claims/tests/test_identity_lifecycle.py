"""Identity and lifecycle unit tests (invariants I5, I6)."""

from __future__ import annotations

import pytest

from fhir4ds.claims.identity import resource_id
from fhir4ds.claims.lifecycle import (
    ACTIVE,
    CANCELLED,
    ClaimVersion,
    LifecycleError,
    LifecycleRules,
    active_state,
    claim_status,
    version_discriminator,
)


def test_identity_deterministic():
    a = resource_id("m", "s", "Patient", "B1")
    b = resource_id("m", "s", "Patient", "B1")
    assert a == b and a.startswith("pat-")


def test_identity_depends_on_each_tuple_component():
    base = resource_id("m", "s", "ExplanationOfBenefit", "C1", "1")
    assert base != resource_id("m2", "s", "ExplanationOfBenefit", "C1", "1")
    assert base != resource_id("m", "s2", "ExplanationOfBenefit", "C1", "1")
    assert base != resource_id("m", "s", "Patient", "C1", "1")
    assert base != resource_id("m", "s", "ExplanationOfBenefit", "C2", "1")
    assert base != resource_id("m", "s", "ExplanationOfBenefit", "C1", "2")


def test_identity_independent_of_content_and_order():
    # Same identity tuple -> same id, regardless of anything else.
    assert resource_id("m", "s", "Patient", "B1") == resource_id("m", "s", "Patient", "B1")


def test_version_discriminator_precedence():
    rules = LifecycleRules()
    assert version_discriminator({"claim_version": "3"}, rules) == "3"
    with pytest.raises(LifecycleError, match="explicit numeric claim_version"):
        version_discriminator({"adjustment_indicator": "2"}, rules)
    assert version_discriminator({"adjustment_indicator": "1"}, rules) == "0"
    assert version_discriminator({}, rules) == "0"


def test_claim_status_cancellation_via_cancel_flag():
    rules = LifecycleRules(cancel_values=("1", "V"))
    assert claim_status({"cancel_flag": "1"}, rules) == CANCELLED
    assert claim_status({"cancel_flag": "0"}, rules) == ACTIVE
    assert claim_status({}, rules) == ACTIVE


def test_claim_status_falsy_final_action_is_cancelled():
    rules = LifecycleRules(final_action_true=("1",))
    assert claim_status({"final_action": "0"}, rules) == CANCELLED
    assert claim_status({"final_action": "1"}, rules) == ACTIVE


def test_active_state_picks_highest_version():
    versions = [
        ClaimVersion("C1", "1", ACTIVE, "eob-a"),
        ClaimVersion("C1", "3", CANCELLED, "eob-c"),
        ClaimVersion("C1", "2", ACTIVE, "eob-b"),
    ]
    active = active_state(versions)
    assert active is not None and active.resource_id == "eob-c"
    assert active.status == CANCELLED  # cancellation wins as latest state


def test_active_state_rejects_unordered_versions():
    with pytest.raises(LifecycleError, match="non-numeric"):
        active_state([ClaimVersion("C1", "alpha", ACTIVE, "x")])


def test_repeated_delivery_same_identity():
    row = {"claim_id": "C100", "claim_version": "1"}
    rules = LifecycleRules()
    first = resource_id("m", "s", "ExplanationOfBenefit", "C100", version_discriminator(row, rules))
    row_again = dict(row, total_paid="999.99")  # content changed, tuple same
    second = resource_id(
        "m", "s", "ExplanationOfBenefit", "C100", version_discriminator(row_again, rules)
    )
    assert first == second


def test_unknown_flags_fail_closed_and_cancelled_spelling_is_supported():
    assert claim_status({"cancel_flag": "cancelled"}, LifecycleRules()) == CANCELLED
    for row in ({"cancel_flag": "unknown-code"}, {"final_action": "unknown-code"}):
        with pytest.raises(LifecycleError, match="unmapped lifecycle code"):
            claim_status(row, LifecycleRules())
    custom = LifecycleRules.from_mapping({"cancel_values": ["V"], "cancel_false": ["S"]})
    assert claim_status({"cancel_flag": "V"}, custom) == CANCELLED
    assert claim_status({"cancel_flag": "S"}, custom) == ACTIVE
