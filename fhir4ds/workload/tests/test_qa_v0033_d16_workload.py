"""v0.0.33 Domain 6-adjacent workload finding (QA-D16-001): a comparison whose
element is read THROUGH a call is not a predicate on the raw element.

``[Encounter] E where E.subject.refId() = 'x'`` compares the function's result.
The contract recorded ``Encounter.subject = 'x'`` as ``supported`` and the
assessment answered ``assessed`` with 0 records on a row the CQL selects. The
package taxonomy: "Everything else (... a call ...) is a ``partial``
requirement" (``fhir4ds/workload/AGENTS.md``), so the assessment answers
``predicate_not_evaluable`` (INV-8: never a defaulted zero).
"""

from __future__ import annotations

import typing as _t

import pytest

from fhir4ds.workload import RequirementKind, RequirementStatus
from fhir4ds.workload.assess import AssessmentStatus, InputReason

from .test_assess_workload import assess_workload, connect
from .test_extract_workload_contract import extract

HELPERS = """
library Helpers version '1.0.0'
using QICore version '6.0.0'
context Patient
define fluent function refId(ref Reference): ref.reference
define fluent function firstCode(cc CodeableConcept): First(cc.coding).code
"""


def test_a_predicate_through_a_user_defined_call_is_partial():
    cql = extract(
        'define "ByRef": [Encounter] E where E.subject.refId() = \'x\'\n'
        'define "ByCode": [Encounter] E where E.type.firstCode() = \'ov\'\n',
        includes={"Helpers": HELPERS},
    )
    predicates = [r for r in cql.requirements if r.kind == RequirementKind.PREDICATE]
    assert sorted(r.element_path for r in predicates) == ["subject", "type"]
    assert all(r.status == RequirementStatus.PARTIAL for r in predicates)
    # the coverage never calls a definition holding such a predicate fully supported
    coverage = cql.to_dict()["coverage"]
    assert (coverage["fully_supported"], coverage["partial"]) == (0, 2), coverage

    db = connect([
        # the CQL selects e1 twice; a raw-element count would answer 0
        ("e1", "Encounter", {"resourceType": "Encounter", "id": "e1",
                             "subject": {"reference": "Patient/x"},
                             "type": [{"coding": [{"system": "http://sn", "code": "ov"}]}]}, "p1"),
        ("e2", "Encounter", {"resourceType": "Encounter", "id": "e2",
                             "subject": {"reference": "Patient/y"}}, "p2"),
    ])
    assessment = assess_workload(cql, db)
    rows = [r for r in assessment.requirements if r.kind == "predicate"]
    assert all(r.status == AssessmentStatus.UNAVAILABLE for r in rows), [
        (r.requirement_id, r.status, r.unavailable_inputs) for r in rows]
    assert all(
        tuple(i.reason for i in r.unavailable_inputs) == (InputReason.PREDICATE_NOT_EVALUABLE,)
        for r in rows
    ), [r.unavailable_inputs for r in rows]
    assert all(r.matching_records is None for r in rows)


# ---------------------------------------------------------------------------
# QA-D16-002: the grouped statements run under a bounded thread count
# ---------------------------------------------------------------------------

def _settings(connection: _t.Any) -> tuple[int, str]:
    threads, flush = connection.execute(
        "SELECT current_setting('threads'), current_setting('allocator_flush_threshold')"
    ).fetchone()
    return int(threads), str(flush)


@pytest.mark.parametrize("caller_threads", [None, 1], ids=["default", "caller-lower"])
def test_the_grouped_statements_run_with_bounded_threads_and_restore_them(
    monkeypatch, caller_threads,
):
    """Measured on CMS125 over 13 Condition rows: +109 GB of address space with
    ``threads`` at one per core (32), +22 GB under the cap; the connection gets
    its own settings back, and a caller's LOWER thread count is kept."""
    import fhir4ds.workload.assess as assess_module

    from .test_assess_workload import contract as make_contract, requirement

    db = connect()
    if caller_threads is not None:
        db.execute(f"SET threads = {caller_threads}")
    before = _settings(db)
    seen: list[tuple[int, str]] = []
    real_build = assess_module.build_grouped_query

    def recording_build(*args: _t.Any, **kwargs: _t.Any) -> str:
        seen.append(_settings(db))
        return real_build(*args, **kwargs)

    monkeypatch.setattr(assess_module, "build_grouped_query", recording_build)
    cql = make_contract(
        requirement(RequirementKind.ELEMENT, "Encounter", element_path="status"),
        requirement(RequirementKind.RESOURCE, "Encounter"),
    )
    assess_workload(cql, db)
    assert len(seen) == 1
    assert seen[0][0] == min(before[0], assess_module.ASSESS_MAX_THREADS)
    assert _to_bytes(seen[0][1]) <= _to_bytes("8MB")
    assert _settings(db) == before


def _to_bytes(text: str) -> int:
    """``'7.6 MiB'``, ``'134217728B'`` and ``'8MB'`` (however a DuckDB slot renders it)."""
    digits = "".join(ch for ch in text if ch.isdigit() or ch == ".")
    unit = text[len(digits):].strip().upper()
    return int(float(digits) * {"B": 1, "KB": 10**3, "MB": 10**6, "KIB": 1 << 10, "MIB": 1 << 20}[unit])
