"""Declarative delivery scenarios for the lifecycle of a claims feed.

A scenario is an ordered list of deliveries into one database. A delivery can
carry overlays — SQL statements against the contract tables — that stand for
what a later feed would contain (a revised claim, a cancellation, a malformed
row). Whether a delivery must be accepted is declared here; what the state must
be afterwards is NOT: that is computed from the delivered rows by
``reconcile.expected_active_state``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

_UUID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")


def _check_id(value: str) -> str:
    if not _UUID.match(value):
        raise ValueError(f"claim id is not a UUID: {value!r}")
    return value


def _pick_claims(con, count: int) -> list[str]:
    """Deterministically choose claims that have at least one line and one diagnosis."""
    rows = con.execute(
        """
        SELECT h.claim_id
        FROM synthea_contract_medical_header AS h
        WHERE EXISTS (SELECT 1 FROM synthea_contract_medical_line l
                      WHERE l.claim_id = h.claim_id AND l.claim_version = h.claim_version)
          AND EXISTS (SELECT 1 FROM synthea_contract_diagnosis d
                      WHERE d.claim_id = h.claim_id AND d.claim_version = h.claim_version)
        ORDER BY h.claim_id
        LIMIT ?
        """,
        [count],
    ).fetchall()
    if len(rows) < count:
        raise RuntimeError(f"dataset has only {len(rows)} claims with lines and diagnoses; need {count}")
    return [_check_id(row[0]) for row in rows]


def _copy_version(claim_id: str, new_version: str, set_clause: str = "") -> list[str]:
    """Deliver a complete new version of one claim: header plus all of its rows."""
    return [
        f"INSERT INTO synthea_contract_medical_header "
        f"SELECT * REPLACE ('{new_version}' AS claim_version {(', ' + set_clause) if set_clause else ''}) "
        f"FROM synthea_contract_medical_header WHERE claim_id = '{claim_id}' AND claim_version = '0'",
        f"INSERT INTO synthea_contract_medical_line "
        f"SELECT * REPLACE ('{new_version}' AS claim_version) FROM synthea_contract_medical_line "
        f"WHERE claim_id = '{claim_id}' AND claim_version = '0'",
        f"INSERT INTO synthea_contract_diagnosis "
        f"SELECT * REPLACE ('{new_version}' AS claim_version) FROM synthea_contract_diagnosis "
        f"WHERE claim_id = '{claim_id}' AND claim_version = '0'",
    ]


@dataclass(frozen=True)
class Delivery:
    delivery_id: str
    accepted: bool
    purpose: str
    overlays: tuple[str, ...] = field(default_factory=tuple)
    refusal_reason: str = ""


@dataclass(frozen=True)
class Scenario:
    name: str
    description: str
    deliveries: tuple[Delivery, ...]
    checks: tuple[str, ...] = (
        "reconciliation_zero",
        "state_matches_expected",
        "patient_isolation",
        "version_isolation",
    )


def scenarios(con) -> dict[str, Scenario]:
    """All scenarios, bound to the dataset loaded in ``con``."""
    first, second = _pick_claims(con, 2)
    base = Delivery("delivery-1", True, "first complete delivery of the feed")
    return {
        "first_delivery": Scenario(
            "first_delivery",
            "One complete delivery of the feed.",
            (base,),
        ),
        "repeat_delivery": Scenario(
            "repeat_delivery",
            "The same feed delivered twice: byte-identical resources, state unchanged.",
            (base, Delivery("delivery-2", True, "identical feed delivered again")),
        ),
        "revision": Scenario(
            "revision",
            "A revised version of one claim supersedes version 0; version 0 is kept.",
            (base, Delivery("delivery-2", True, "version 1 of the first claim", tuple(_copy_version(first, "1", "total_paid + 100 AS total_paid")))),
        ),
        "cancellation": Scenario(
            "cancellation",
            "A revision, then a cancellation as version 2. Nothing is deleted; the "
            "current state of the claim is cancelled.",
            (
                base,
                Delivery("delivery-2", True, "version 1 of the first claim", tuple(_copy_version(first, "1"))),
                Delivery("delivery-3", True, "version 2 cancels the first claim", tuple(_copy_version(first, "2", "'1' AS cancel_flag"))),
            ),
        ),
        "out_of_order": Scenario(
            "out_of_order",
            "Version 5 is delivered before version 3. The older version must not "
            "demote the current state.",
            (
                base,
                Delivery("delivery-2", True, "version 5 of the first claim", tuple(_copy_version(first, "5"))),
                Delivery("delivery-3", True, "version 3 of the first claim, delivered late", tuple(_copy_version(first, "3"))),
            ),
        ),
        "invalid_required_null": Scenario(
            "invalid_required_null",
            "A delivery in which a required line code is null. It is refused and "
            "the prior complete state is untouched.",
            (
                base,
                Delivery(
                    "delivery-2",
                    False,
                    "one line loses its required code",
                    (
                        "UPDATE synthea_contract_medical_line SET code = NULL "
                        f"WHERE claim_id = '{second}' AND claim_version = '0' "
                        "AND line_number = (SELECT min(line_number) FROM synthea_contract_medical_line "
                        f"WHERE claim_id = '{second}' AND claim_version = '0')",
                    ),
                    refusal_reason="claims.required-field-nulls",
                ),
            ),
        ),
        "childless_version": Scenario(
            "childless_version",
            "A new version of a claim arrives without any line or diagnosis. "
            "It is accepted (a version may legitimately have no lines); what "
            "must hold is that version 0 keeps its own rows and that none of "
            "them move to the new version. The current claim then has no lines, "
            "which is recorded as a behaviour for the owner to review.",
            (
                base,
                Delivery(
                    "delivery-2",
                    True,
                    "version 1 of the second claim without its child rows",
                    (_copy_version(second, "1")[0],),
                ),
            ),
        ),
    }


SCENARIO_NAMES = (
    "first_delivery",
    "repeat_delivery",
    "revision",
    "cancellation",
    "out_of_order",
    "invalid_required_null",
    "childless_version",
)
