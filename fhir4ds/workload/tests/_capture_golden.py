"""Capture the goldens of ``test_replay_golden.py`` on an untouched tree.

Run ONCE at ``dev`` ``8e87a218eb5`` (FHIR4-191), before ``add_field`` and the
version-2 impacts file exist::

    PYTHONPATH=$PWD python3 -m fhir4ds.workload.tests._capture_golden

Do not run it again: its output IS the expectation, so re-capturing on a
changed tree would pin the change instead of detecting it.
"""

from __future__ import annotations

import json

import duckdb

from fhir4ds.workload import assess_workload
from fhir4ds.workload.replay import run_replay
from fhir4ds.workload.tests import _golden_case as case
from fhir4ds.workload.tests import test_replay as fixture


class _Recorder:
    """Passes every call through and keeps the SQL text of each statement."""

    def __init__(self, connection) -> None:
        self._connection = connection
        self.statements: list[str] = []

    def execute(self, sql: str, *args):
        self.statements.append(sql)
        return self._connection.execute(sql, *args)


def main() -> None:
    import tempfile

    with tempfile.TemporaryDirectory() as directory:
        db = fixture.snapshot(fixture.Path(directory) / "snapshot.duckdb")
        result = run_replay(
            db, contract=fixture.CONTRACT, cql_text=fixture.CQL, library_loader=fixture.loader,
            populations=fixture.POPULATIONS, findings=case.PER_OP_FINDINGS,
            edits=case.per_op_edits(fixture.encounter),
        )
        with duckdb.connect(str(db), read_only=True) as connection:
            recorder = _Recorder(connection)
            assess_workload(fixture.CONTRACT, recorder, snapshot_identity="golden")
    impacts = json.dumps(result.measure_impacts(), sort_keys=True, indent=1, ensure_ascii=False) + "\n"
    grouped = [
        statement for statement in recorder.statements
        if statement.startswith('WITH "fhir4ds_workload_rows" AS MATERIALIZED')
    ]
    if len(grouped) != len({str(r.resource_type) for r in fixture.CONTRACT.requirements if r.resource_type}):
        raise RuntimeError(f"expected one grouped query per resource type, recorded {len(grouped)}")
    case.MEASURE_IMPACTS_GOLDEN.write_text(impacts, encoding="utf-8")
    case.GROUPED_QUERY_GOLDEN.write_text(json.dumps(grouped, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"wrote {case.MEASURE_IMPACTS_GOLDEN.name} ({len(result.impacts)} items) and "
          f"{case.GROUPED_QUERY_GOLDEN.name} ({len(grouped)} queries)")


if __name__ == "__main__":
    main()
