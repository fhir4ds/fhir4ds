"""The per-op replay case whose impact mapping is pinned byte for byte (FHIR4-191).

The findings and edits are those of
``test_replay.py::test_replay_states_per_edit_op_and_the_original_is_unchanged``.
``fhir4ds/workload/tests/fixtures/golden/`` holds what the tree at ``dev``
``8e87a218eb5`` answered for them, BEFORE the ``add_field`` operation and the
version-2 impacts file existed; ``test_replay_golden.py`` compares against it.
"""

from __future__ import annotations

from pathlib import Path

from fhir4ds.workload.replay import ReplayFinding

PER_OP_FINDINGS = [ReplayFinding(name, patient, potential) for name, patient, potential in [
    ("set", "p1", True), ("nochange", "p1", True), ("coding", "p1", True), ("delete", "p2", True),
    ("remove", "p2", True), ("add", "p1", True), ("outside", "p1", True), ("malformed", "p1", True),
    ("absent-resource", "p1", True), ("absent-field", "p1", True), ("foreign-patient", "p1", True),
    ("existing", "p1", True), ("no-owner", "p1", True),
    ("no-edit-potential", "p1", True), ("no-edit-not-potential", "p3", False),
    ("no-patient", None, False), ("unknown-patient", "p9", False), ("batched", "p2", True),
]]


def per_op_edits(encounter) -> dict[str, list[dict]]:
    """``encounter(rid, status, code)`` builds the fixture's Encounter resource."""
    return {
        "set": [{"op": "set_field", "resource": "Encounter/e1", "path": "status", "value": "finished"}],
        "nochange": [{"op": "set_field", "resource": "Encounter/e1", "path": "status", "value": "arrived"}],
        "coding": [{"op": "add_coding", "resource": "Encounter/e3", "path": "type.0",
                    "coding": {"system": "http://sn", "code": "ov"}}],
        "delete": [{"op": "delete_field", "resource": "Encounter/e2", "path": "type"}],
        "remove": [{"op": "remove_resource", "resource": "Encounter/e2"}],
        "add": [{"op": "add_resource", "resource": encounter("e9", "finished", "ov")
                 | {"subject": {"reference": "Patient/p1"}}}],
        "no-owner": [{"op": "add_resource", "resource": encounter("e7", "finished", "ov")}],
        "outside": [{"op": "rename_coding", "resource": "Encounter/e1"}],
        "malformed": [{"op": "set_field", "resource": "Encounter/e1", "value": "finished"}],
        "absent-resource": [{"op": "set_field", "resource": "Encounter/zz", "path": "status", "value": "x"}],
        "absent-field": [{"op": "delete_field", "resource": "Encounter/e1", "path": "nope"}],
        "foreign-patient": [{"op": "add_resource", "resource": encounter("e8", "finished", "ov")
                             | {"subject": {"reference": "Patient/p2"}}}],
        "existing": [{"op": "add_resource", "resource": encounter("e1", "finished", "ov")}],
    }


GOLDEN_DIR = Path(__file__).parent / "fixtures" / "golden"
MEASURE_IMPACTS_GOLDEN = GOLDEN_DIR / "measure_impacts_per_op.json"
GROUPED_QUERY_GOLDEN = GOLDEN_DIR / "grouped_query_per_op.json"
#: the tree the goldens were captured on
GOLDEN_BASE = "8e87a218eb5"
