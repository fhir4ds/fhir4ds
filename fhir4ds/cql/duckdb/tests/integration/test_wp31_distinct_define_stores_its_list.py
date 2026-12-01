"""WP-31 (shape): a define whose body is `distinct <list>` is filed as the LIST it stores.

`define "DIds": distinct "Ids"` over `define "Ids": [Observation] O return O.id` was filed as
element rows, although its CTE holds ONE row per patient whose value column IS the whole list.
The population projection wrapped it again (`[['o1', 'o2', 'o3']]`) and every consumer read the
list as one element: `"DIds" contains 'o2'` was False and `Count(distinct "DIds")` was 1, with no
error. The definition-shape inference (``translator.py``) now files it as a stored list, exactly
like `intersect` / `except` (FHIR4-67).

The correlation of `distinct` over an INLINE query is the previous commit's
(``test_wp31_distinct_over_an_inline_query_is_correlated_to_the_patient.py``), whose harness this
file imports.
"""


from __future__ import annotations

import pytest

from fhir4ds.cql.duckdb.tests.integration.test_wp31_distinct_over_an_inline_query_is_correlated_to_the_patient import (
    _GIVENS,
    _HEADER,
    _IDS,
    _LEAK_CASES,
    _LIST_ANSWERS,
    _P1,
    _P2,
    _P4,
    _answers,
    _assert_absent,
    _assert_element,
    _assert_whole,
    _define_sql,
    _engines,
    _load,
    _norm,
    _one,
    _python_connection,
    _resources,
    _run,
    _translate,
)

#: (a) a define whose body is `distinct <list>` -> the answer per patient
_SHAPE_CASES: dict[str, tuple[str, tuple[object, ...]]] = {
    "reference to an element-rows define": ('distinct "Ids"', _IDS),
    "inline query": ("distinct ([Observation] O return O.id)", _IDS),
    "inline navigation": ("distinct Patient.name.given", _GIVENS),
    "query over a list literal": ("distinct (from ({1, 1, 2}) X return X)", ((1, 2),) * 4),
}
_DIDS = 'define "DIds": distinct "Ids"\n'
#: consumers of ``define "DIds": distinct "Ids"`` -> the answer per patient (each sits after the define)
_CONSUMERS: dict[str, tuple[str, tuple[object, ...]]] = {
    "Count": ('Count("DIds")', (3, 1, 0, 1)),
    "Length": ('Length("DIds")', (3, 1, 0, 1)),
    "Count(distinct)": ('Count(distinct "DIds")', (3, 1, 0, 1)),
    "exists": ('exists("DIds")', (True, True, False, True)),
    "contains own": ('"DIds" contains \'o2\'', (True, False, False, False)),
    "contains other": ('"DIds" contains \'o9\'', (False, True, False, False)),
    "contains other 2": ('"DIds" contains \'o7\'', (False, False, False, True)),
    "alias of the define": ('"DIds"', _IDS),
    "alias contains own": ('define "A": "DIds"\ndefine "R": "A" contains \'o2\'', (True, False, False, False)),
}
#: consumers whose answer is ONE element: it must be one of the patient's OWN ids
_ELEMENT_CONSUMERS: dict[str, tuple[str, tuple[tuple[str, ...] | None, ...]]] = {
    "First": ('First("DIds")', (_P1, _P2, None, _P4)),
    "indexer": ('"DIds"[0]', (_P1, _P2, None, _P4)),
    "singleton of Take 1": ('singleton from Take("DIds", 1)', (_P1, _P2, None, _P4)),
}


#: the (a) cases whose values are the patients' ids — the only ones the "absent" check can read
_SHAPE_ID_CASES = frozenset({"reference to an element-rows define", "inline query"})


# --------------------------------------------------------------------------- (a) the shape
@pytest.mark.parametrize("label", sorted(_SHAPE_CASES))
def test_a_distinct_define_stores_the_list_it_holds(label: str) -> None:
    expression, expected = _SHAPE_CASES[label]
    library = _one(expression)
    for engine, con in _engines():
        table = _run(con, library, {"R": "R"})
        _assert_whole(engine, label, table["R"], expected)
        if label in _SHAPE_ID_CASES:
            _assert_absent(engine, label, table["R"])
        body = _define_sql(_translate(con, library, {"R": "R"})[1], "R")
        assert "list_distinct(" in body or '"Distinct"(' in body, f"[{engine}] {label}: {body!r}"


def test_the_consumers_of_the_define_read_elements_not_a_list_of_a_list() -> None:
    for engine, con in _engines():
        for label, (expression, expected) in _CONSUMERS.items():
            # a case that carries its own defines writes them out; the rest sit in `define "R"`
            library = _HEADER + _DIDS + (expression if "\n" in expression else f'define "R": {expression}') + "\n"
            table = _run(con, library, {"R": "R"})
            _assert_whole(engine, label, table["R"], expected)
        for label, (expression, expected) in _ELEMENT_CONSUMERS.items():
            table = _run(con, _HEADER + _DIDS + f'define "R": {expression}\n', {"R": "R"})
            _assert_element(engine, label, table["R"], expected)


def test_the_define_is_filed_as_a_stored_list() -> None:
    from fhir4ds.cql.translator.context import RowShape

    with _python_connection() as con:
        _load(con, _resources())
        translator, _ = _translate(
            con, _HEADER + 'define "DIds": distinct "Ids"\ndefine "DG": distinct Patient.name.given\n',
            {"DIds": "DIds", "DG": "DG"},
        )
        for name in ("DIds", "DG"):
            meta = translator._context.definition_meta[name]
            context = f"{name}: cql_type={meta.cql_type!r} stores_list_value={meta.stores_list_value} shape={meta.shape}"
            assert meta.stores_list_value is True, context
            assert meta.shape == RowShape.PATIENT_SCALAR, context
            assert meta.cql_type == "List<String>", context



@pytest.mark.parametrize("label", sorted(_LIST_ANSWERS))
def test_a_distinct_define_over_an_inline_query_is_the_flat_list_of_the_patients_own_ids(label: str) -> None:
    """Correlated by the previous commit; this one makes the define's own column the flat list."""
    expression, expected = _LEAK_CASES[label]
    for engine, con in _engines():
        table = _run(con, _one(expression), {"R": "R"})
        _assert_whole(engine, label, table["R"], expected)



def test_the_distinct_list_answers_the_same_every_time() -> None:
    """The per-patient list is a correlated aggregate: repeat at the DEFAULT thread count."""
    rows = _resources()
    shapes = ((("qa", "qb"), ["Quinn", "Quinn"]), ((), None), (("sc",), ["Sam"]))
    expected: dict[str, tuple[str, ...]] = {"p1": _P1, "p2": _P2, "p3": (), "p4": _P4}
    for index in range(240):
        patient_id = f"x{index:03d}"
        prefixes, given = shapes[index % 3]
        patient: dict = {"resourceType": "Patient", "id": patient_id}
        if given:
            patient["name"] = [{"family": patient_id, "given": given}]
        rows.append((patient_id, "Patient", patient_id, patient))
        expected[patient_id] = tuple(sorted(f"{prefix}{index:03d}" for prefix in prefixes))
        for number, observation_id in enumerate(expected[patient_id]):
            rows.append((f"{patient_id}-{number}", "Observation", patient_id, {
                "resourceType": "Observation", "id": observation_id, "status": "final",
                "subject": {"reference": f"Patient/{patient_id}"},
            }))
    columns = {"R": "R", "D": "D"}
    patient_count = len(expected)
    library = _HEADER + 'define "R": distinct ([Observation] O return O.id)\ndefine "D": distinct "Ids"\n'
    for engine, con in _engines(rows):
        _, sql = _translate(con, library, columns)
        reference = None
        for _ in range(25):
            table = _answers(con, sql, columns)
            snapshot = {name: {pid: _norm(values) for pid, values in table[name].items()} for name in table}
            assert all(len(values) == patient_count for values in snapshot.values()), \
                f"[{engine}] a patient did not answer"
            if reference is None:
                reference = snapshot
                for name in snapshot:
                    for patient_id, ids in snapshot[name].items():
                        assert ids == expected[patient_id], \
                            f"[{engine}] {name}: {patient_id} answered {ids}, expected {expected[patient_id]}"
            assert snapshot == reference, f"[{engine}] the answers changed between executions"
