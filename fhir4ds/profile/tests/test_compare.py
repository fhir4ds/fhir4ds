"""``compare`` (plan 5.6; test strategy "CLI"; INV-5, INV-6, INV-7).

Every profile here derives from one cheap capture (two patients, a trivial
library) read back through ``Profile.from_dict``, so each case is a real
artifact shape. The comparator and the identity check are the engine-side ones
the command line passes (``fhir4ds.profile.bindings``): the pure module has
no copy of either.
"""

from __future__ import annotations

import copy
import dataclasses
import json

import duckdb
import pytest

from fhir4ds.dqm.tests.conformance.content_digest import classify, measure_content
from fhir4ds.profile import bindings
from fhir4ds.profile.capture import capture_profile
from fhir4ds.profile.compare import (
    ABOVE_NOISE,
    COST,
    EXIT_NOT_EQUIVALENT,
    EXIT_OK,
    EXIT_REFUSED,
    INFORMATIONAL,
    NO_NOISE_BAND,
    NOT_COMPARABLE,
    REFUSED_FIELDS,
    SETTINGS_DIFFER,
    WITHIN_NOISE,
    _format,
    compare_profiles,
    render_markdown,
    result_to_dict,
)
from fhir4ds.profile.schema import MEASURED, UNAVAILABLE, Metric, Profile, unavailable
from fhir4ds.workload.identity import WorkloadIdentity

from .test_capture import TRIVIAL_CQL
from .test_schema import STATUSES, _plain_numbers

PATIENTS = [("p1", "female"), ("p2", "male"), ("p3", "female")]
IDENTITY = WorkloadIdentity(
    "tiny", "1", "contract-hash", {"kind": "named", "name": "tiny"}, ("http://vs/a",),
    {"IP": ("IP",)}, {"Measurement Period": {"start": "2020-01-01", "end": "2020-12-31"}},
)


@pytest.fixture(scope="module")
def base() -> Profile:
    connection = duckdb.connect(config={"allow_unsigned_extensions": True})
    try:
        connection.execute("CREATE TABLE resources(patient_ref VARCHAR, resourceType VARCHAR, resource VARCHAR, id VARCHAR)")
        for pid, gender in PATIENTS:
            connection.execute("INSERT INTO resources VALUES (?, 'Patient', ?, ?)", [pid, json.dumps({"resourceType": "Patient", "id": pid, "gender": gender}), pid])
        profile = capture_profile(
            connection, identity=IDENTITY, cql_text=TRIVIAL_CQL, library_loader=None,
            populations={"IP": "IP"}, parameters=IDENTITY.parameters,
            patient_ids=[p for p, _ in PATIENTS], repeats=1,
        )
    finally:
        connection.close()
    assert profile.error is None and profile.results.status.value == 3
    return profile


def _read(profile: Profile) -> Profile:
    return Profile.from_dict(json.loads(json.dumps(profile.to_dict(), sort_keys=True)))


def _with_results(profile: Profile, records: list[dict]) -> Profile:
    """The same profile with other result rows and the digest of them."""
    columns = profile.results.columns
    return _read(dataclasses.replace(
        profile,
        results=dataclasses.replace(
            profile.results,
            rows=[[json.dumps(row.get(name)) for name in columns] for row in records],
            content=measure_content(records),
        ),
    ))


def _records(profile: Profile) -> list[dict]:
    columns = profile.results.columns
    return [dict(zip(columns, (json.loads(cell) for cell in row), strict=True)) for row in profile.results.rows]


#: the comparison's structure, not a measurement (like ``repeats`` on a profile)
STRUCTURAL = ("exit_code",)


def _assert_labelled(comparison) -> None:
    """INV-3 over the ``compare.json`` document: every metric names a status and
    a source; no number sits outside a Metric except the exit code."""
    document = json.loads(json.dumps(result_to_dict(comparison), sort_keys=True))
    bare = [path for path, _ in _plain_numbers(document) if path.rsplit(".", 1)[-1].rstrip("]") not in STRUCTURAL
            and not path.startswith(".before") and not path.startswith(".after")]
    assert bare == []
    metrics = list(_metrics(document))
    assert metrics
    for metric in metrics:
        assert metric["status"] in STATUSES and metric["source"], metric
        if metric["status"] == "unavailable":
            assert metric["value"] is None and metric["reason"], metric
        else:
            assert metric["value"] is not None, metric


def _metrics(node):
    if isinstance(node, dict):
        if node.get("status") in STATUSES and "source" in node and "value" in node:
            yield node
        else:
            for value in node.values():
                yield from _metrics(value)
    elif isinstance(node, list):
        for value in node:
            yield from _metrics(value)


def _compare(before: Profile, after: Profile):
    return compare_profiles(before, after, classify=classify, verify_field=bindings.verify_identity_field)


# -- INV-5: one test per refused field ---------------------------------------------------


def _refused(field: str, before: Profile, after: Profile):
    comparison = _compare(before, after)
    assert comparison.exit_code == EXIT_REFUSED, (field, comparison.refusal)
    assert comparison.refusal is not None and comparison.refusal.field == field
    assert comparison.costs is None and comparison.equivalence is None
    markdown = render_markdown(comparison)
    assert "REFUSED" in markdown and field in markdown
    assert "|---" not in markdown  # no cost table
    return comparison


def test_refuses_another_snapshot(base: Profile) -> None:
    doc = copy.deepcopy(base.identity.workload)
    doc["snapshot"] = {"kind": "named", "name": "another export"}
    after = _read(dataclasses.replace(base, identity=dataclasses.replace(base.identity, workload=doc)))
    _refused("snapshot", base, after)


def test_refuses_another_contract_hash(base: Profile) -> None:
    doc = copy.deepcopy(base.identity.workload)
    doc["contract_hash"] = "another-contract"
    after = _read(dataclasses.replace(base, identity=dataclasses.replace(base.identity, workload=doc)))
    _refused("contract_hash", base, after)


def test_refuses_another_terminology(base: Profile) -> None:
    doc = copy.deepcopy(base.identity.workload)
    doc["terminology"] = ["http://vs/a", "http://vs/b"]
    after = _read(dataclasses.replace(base, identity=dataclasses.replace(base.identity, workload=doc)))
    _refused("terminology", base, after)


def test_refuses_another_population_selection(base: Profile) -> None:
    """A CONSISTENT artifact of another selection: the identity and the executed populations
    both change (an identity that contradicts its run is refused by the loader, PR124-R02)."""
    doc = copy.deepcopy(base.identity.workload)
    doc["populations"] = {"IP": ("IP",), "Other": ("IP",)}
    run = dataclasses.replace(base.identity.run, populations={"IP": "IP", "Other": "IP"})
    after = _read(dataclasses.replace(base, identity=dataclasses.replace(base.identity, workload=doc, run=run)))
    _refused("populations", base, after)


def test_refuses_other_parameters(base: Profile) -> None:
    doc = copy.deepcopy(base.identity.workload)
    doc["parameters"] = {"Measurement Period": {"start": "2021-01-01", "end": "2021-12-31"}}
    run = dataclasses.replace(base.identity.run, parameters=doc["parameters"])
    after = _read(dataclasses.replace(base, identity=dataclasses.replace(base.identity, workload=doc, run=run)))
    _refused("parameters", base, after)


def test_the_same_workload_is_not_refused(base: Profile) -> None:
    assert set(REFUSED_FIELDS) == {"snapshot", "contract_hash", "terminology", "populations", "parameters"}
    assert _compare(base, _read(base)).refusal is None


# -- REV-008: workload id and version are not a refusal, but a warning ---------------------


def test_another_workload_id_or_version_is_a_warning_not_a_refusal(base: Profile) -> None:
    """Plan 5.6 step 1 does not refuse on ``workload_id`` / ``workload_version``; step 2
    says any identity difference that is not a refusal is reported."""
    for key in ("workload_id", "workload_version"):
        workload = dict(base.identity.workload, **{key: "other"})
        other = _read(dataclasses.replace(base, identity=dataclasses.replace(base.identity, workload=workload)))
        comparison = _compare(base, other)
        assert comparison.refusal is None and comparison.exit_code == EXIT_OK, (key, comparison.refusal)
        assert [(d.area, d.field) for d in comparison.warnings] == [("workload", key)], key
        warning = next(d for d in comparison.warnings if d.field == key)
        assert (warning.before, warning.after) == (base.identity.workload[key], "other") and warning.effect
        assert f"WARNING, workload: {key} differs" in render_markdown(comparison)
    assert _compare(base, base).warnings == []


# -- step 2: warnings --------------------------------------------------------------------


def _engine(base: Profile, **changes) -> Profile:
    return _read(dataclasses.replace(base, identity=dataclasses.replace(
        base.identity, engine=dataclasses.replace(base.identity.engine, **changes))))


def _setting(base: Profile, **changes) -> Profile:
    return _read(dataclasses.replace(base, identity=dataclasses.replace(
        base.identity, settings=dataclasses.replace(base.identity.settings, **changes))))


def test_every_engine_and_setting_difference_is_a_warning(base: Profile) -> None:
    cases = {
        "duckdb_version": lambda p: _engine(p, duckdb_version="v0.0.0-test"),
        "native.fhirpath_cpp": lambda p: _engine(p, native=dataclasses.replace(p.identity.engine.native, fhirpath_cpp=False)),
        "platform": lambda p: _engine(p, platform="other-os"),
        "fhir4ds_version": lambda p: _read(dataclasses.replace(p, tool=dataclasses.replace(p.tool, fhir4ds_version="0.0.0"))),
        "threads": lambda p: _setting(p, threads=Metric(1, MEASURED, "duckdb_settings()")),
        "memory_limit": lambda p: _setting(p, memory_limit=Metric("1 GiB", MEASURED, "duckdb_settings()")),
        "temp_directory": lambda p: _setting(p, temp_directory=Metric("/elsewhere", MEASURED, "duckdb_settings()")),
    }
    for field, make in cases.items():
        comparison = _compare(base, make(base))
        assert [d.field for d in comparison.warnings] == [field], (field, comparison.warnings)
        assert comparison.exit_code == EXIT_OK and comparison.costs is not None
        assert field in render_markdown(comparison)
    # a bundle whose content differs (the slot Metric compared first, so both are named)
    bundle = dataclasses.replace(base.identity.engine.bundles["cql"], sha256=Metric("f" * 64, MEASURED, "sha256 of the file"))
    comparison = _compare(base, _engine(base, bundles=dict(base.identity.engine.bundles, cql=bundle)))
    assert [d.field for d in comparison.warnings] == ["bundle cql sha256"]


def test_cost_comparability_settings_label_the_timing_table_and_the_others_do_not(base: Profile) -> None:
    """PR124-R07: every COST_SETTINGS field labels the table (temp_directory included since then)."""
    for name in ("threads", "memory_limit", "temp_directory"):
        comparison = _compare(base, _setting(base, **{name: Metric("changed", MEASURED, "duckdb_settings()")}))
        assert comparison.settings_differ is True, name
        assert SETTINGS_DIFFER in render_markdown(comparison), name
    version = _read(dataclasses.replace(base, tool=dataclasses.replace(base.tool, fhir4ds_version="0.0.0")))
    assert _compare(base, version).settings_differ is False


# -- PR124-R07: every recorded difference is a warning ----------------------------------------


def test_the_settings_compared_are_the_settings_recorded() -> None:
    """``compare`` derives them from ``Settings`` (it imports no capture module); this pins
    that they are exactly ``capture.RECORDED_SETTINGS``."""
    from fhir4ds.profile import capture as capture_module
    from fhir4ds.profile.schema import Settings

    recorded = sorted(f.name for f in dataclasses.fields(Settings) if f.type in ("Metric", Metric))
    assert tuple(recorded) == tuple(sorted(capture_module.RECORDED_SETTINGS)), recorded


def test_a_time_zone_difference_is_a_cost_comparability_warning(base: Profile) -> None:
    """PR124-R2-008: ``TimeZone`` changes how CURRENT_TIMESTAMP renders, so a difference labels
    the timing table; the capture records it and the bare engine reports it on 1.5.6 and 2.0.1."""
    recorded = base.identity.settings.TimeZone
    assert recorded.status == MEASURED and recorded.value
    other = "Etc/UTC" if recorded.value == "UTC" else "UTC"  # never the recorded one
    comparison = _compare(base, _setting(base, TimeZone=Metric(other, MEASURED, "duckdb_settings()")))
    assert [d.field for d in comparison.warnings] == ["TimeZone"], comparison.warnings
    assert comparison.settings_differ is True and SETTINGS_DIFFER in render_markdown(comparison)


def _replace_run(profile: Profile, **changes: object) -> Profile:
    return _read(dataclasses.replace(profile, identity=dataclasses.replace(
        profile.identity, run=dataclasses.replace(profile.identity.run, **changes))))


@pytest.mark.parametrize("name", ["threads", "memory_limit", "temp_directory", "scalar_subquery_error_on_multiple_rows"])
def test_every_recorded_setting_difference_is_a_warning_that_labels_the_table(base: Profile, name: str) -> None:
    before = getattr(base.identity.settings, name)
    other = _setting(base, **{name: Metric(True if isinstance(before.value, bool) else "changed", MEASURED, "duckdb_settings()")})
    comparison = _compare(base, other)
    assert [(d.area, d.field) for d in comparison.warnings] == [("settings", name)], name
    warning = comparison.warnings[0]
    assert (warning.before, warning.after) == (str(before.value), str(getattr(other.identity.settings, name).value))
    assert warning.kind == COST and SETTINGS_DIFFER in warning.effect and comparison.settings_differ is True
    assert SETTINGS_DIFFER in render_markdown(comparison) and f"WARNING, settings [{COST}]: {name} differs" in render_markdown(comparison)


@pytest.mark.parametrize("field", ["native.cql_cpp", "mode"])
def test_a_native_flag_or_engine_mode_difference_affects_cost_comparability(base: Profile, field: str) -> None:
    make = {
        "native.cql_cpp": lambda p: _engine(p, native=dataclasses.replace(p.identity.engine.native, cql_cpp=False)),
        "mode": lambda p: _engine(p, mode="fallback"),
    }[field]
    comparison = _compare(base, make(base))
    warning = next(d for d in comparison.warnings if d.field == field)
    assert warning.kind == COST and comparison.settings_differ is True


def test_the_loaded_extension_list_is_compared_as_a_set(base: Profile) -> None:
    loaded = list(base.identity.engine.extensions_loaded)
    assert len(loaded) >= 2, loaded
    # another order: informational only
    comparison = _compare(base, _engine(base, extensions_loaded=list(reversed(loaded))))
    warning = comparison.warnings[0]
    assert warning.field == "extensions_loaded" and warning.kind == INFORMATIONAL and comparison.settings_differ is False
    # a name on one side only: cost comparability
    comparison = _compare(base, _engine(base, extensions_loaded=loaded[1:]))
    warning = next(d for d in comparison.warnings if d.field == "extensions_loaded")
    assert loaded[0] in warning.effect and warning.kind == COST and comparison.settings_differ is True


def test_the_shadow_preference_list_is_compared_as_a_set(base: Profile) -> None:
    preferred = sorted(set(base.identity.engine.python_preferred_functions) | {"added"})
    comparison = _compare(base, _engine(base, python_preferred_functions=preferred))
    warning = next(d for d in comparison.warnings if d.field == "python_preferred_functions")
    assert "'added'" in warning.effect and warning.kind == COST and comparison.settings_differ is True
    assert "added" in str(warning.after) and "added" not in str(warning.before)


def test_informational_differences_do_not_label_the_table(base: Profile) -> None:
    for field, make in (
        ("duckdb_version", lambda p: _engine(p, duckdb_version="v0.0.0-test")),
        ("platform", lambda p: _engine(p, platform="other-os")),
        ("fhir4ds_version", lambda p: _read(dataclasses.replace(p, tool=dataclasses.replace(p.tool, fhir4ds_version="0.0.0")))),
    ):
        comparison = _compare(base, make(base))
        assert [d.field for d in comparison.warnings] == [field] and comparison.warnings[0].kind == INFORMATIONAL, field
        assert comparison.settings_differ is False and SETTINGS_DIFFER not in render_markdown(comparison), field


@pytest.mark.parametrize("name", ["repeats", "warmup"])
def test_a_repeats_or_warmup_difference_warns_about_the_sample_counts(base: Profile, name: str) -> None:
    other = _replace_run(base, **{name: getattr(base.identity.run, name) + 2})
    comparison = _compare(base, other)
    assert [(d.area, d.field) for d in comparison.warnings] == [("run", name)], comparison.warnings
    warning = comparison.warnings[0]
    assert warning.kind == COST and "different sample counts" in warning.effect and comparison.settings_differ is True
    assert str(getattr(base.identity.run, name)) in warning.effect and str(getattr(other.identity.run, name)) in warning.effect


def test_a_patient_count_difference_is_an_informational_warning(base: Profile) -> None:
    count = base.identity.run.patient_count
    other = _replace_run(base, patient_count=Metric((count.value or 0) + 1, MEASURED, "test"))
    comparison = _compare(base, other)
    assert [(d.area, d.field, d.kind) for d in comparison.warnings] == [("run", "patient_count", INFORMATIONAL)]
    assert comparison.settings_differ is False


# -- INV-6: one test per equivalence class --------------------------------------------------


def test_identical_results_are_equivalent_and_compared(base: Profile) -> None:
    comparison = _compare(base, _read(base))
    assert comparison.exit_code == EXIT_OK
    assert comparison.equivalence.cls == "same" and comparison.equivalence.comparable
    assert comparison.costs is not None
    assert "|---" in render_markdown(comparison)
    _assert_labelled(comparison)


def test_reordered_rows_are_equivalent_with_the_order_named(base: Profile) -> None:
    records = _records(base)
    after = _with_results(base, list(reversed(records)))
    assert classify(base.results.content, after.results.content) == "order"
    comparison = _compare(base, after)
    assert comparison.exit_code == EXIT_OK
    assert comparison.equivalence.cls == "order" and "order" in comparison.equivalence.statement
    assert comparison.costs is not None


def test_different_results_are_not_comparable_and_exit_1(base: Profile) -> None:
    records = _records(base)
    changed = copy.deepcopy(records)
    changed[0][next(k for k in changed[0] if k != "patient_id")] = not changed[0][next(k for k in changed[0] if k != "patient_id")]
    moved = next(k for k in records[0] if k != "patient_id")
    after = _with_results(base, changed)
    comparison = _compare(base, after)
    assert comparison.exit_code == EXIT_NOT_EQUIVALENT
    equivalence = comparison.equivalence
    assert equivalence.cls == "content" and equivalence.comparable is False
    assert [c.name for c in equivalence.moved_columns] == [moved]
    assert [(c.patient, c.column) for c in equivalence.moved_cells] == [(records[0]["patient_id"], moved)]
    assert equivalence.moved_cells_total.value == 1
    assert comparison.costs is None
    markdown = render_markdown(comparison)
    assert NOT_COMPARABLE in markdown and "## Stages" not in markdown and "## Definitions" not in markdown
    assert moved in markdown and str(records[0]["patient_id"]) in markdown


def test_a_missing_result_exits_1_without_costs(base: Profile) -> None:
    after = _read(dataclasses.replace(base, results=dataclasses.replace(base.results, rows=[], content=None)))
    comparison = _compare(base, after)
    assert comparison.exit_code == EXIT_NOT_EQUIVALENT
    assert comparison.equivalence.cls == "missing" and comparison.costs is None
    assert NOT_COMPARABLE in render_markdown(comparison)


# -- cost differences ----------------------------------------------------------------------


def test_a_self_comparison_reports_no_stage_above_the_noise(base: Profile) -> None:
    comparison = _compare(base, _read(base))
    costs = comparison.costs
    assert costs is not None
    assert len(costs.stages) >= 6
    for stage in costs.stages:
        assert stage.delta is not None and stage.delta.value == 0, stage.name
        assert stage.verdict == WITHIN_NOISE, stage.name
    assert costs.statement_identical is True
    assert costs.ctes_added == [] and costs.ctes_removed == []
    assert all(f.delta is not None and f.delta.value == 0 for f in costs.families)
    assert all(d.delta is not None and d.delta.value == 0 for d in costs.operators)
    assert costs.noise_band_ms.value == base.stages.noise_band_ms.value


def test_a_stage_moved_above_the_band_is_said_so(base: Profile) -> None:
    slow = float(base.stages.execute_ms.median.value) + 10_000.0
    stages = dataclasses.replace(base.stages, execute_ms=dataclasses.replace(
        base.stages.execute_ms, median=Metric(slow, MEASURED, base.stages.execute_ms.median.source)))
    after = _read(dataclasses.replace(base, stages=stages))
    verdicts = {s.name: s.verdict for s in _compare(base, after).costs.stages}
    assert verdicts["execute_median"] == ABOVE_NOISE
    assert verdicts["parse_ms"] == WITHIN_NOISE


def test_ctes_added_removed_and_a_definition_status_on_each_side(base: Profile) -> None:
    ctes = list(base.ctes)
    extra = dataclasses.replace(ctes[0], name="A new CTE", start=0, end=10)
    definitions = [dataclasses.replace(d, attribution_status="shared") if d is base.definitions[0] else d for d in base.definitions]
    after = _read(dataclasses.replace(base, ctes=[*ctes, extra], definitions=definitions))
    costs = _compare(base, after).costs
    assert costs is not None
    assert costs.ctes_added == ["A new CTE"] and costs.ctes_removed == []
    row = next(d for d in costs.definitions if d.name == base.definitions[0].name)
    assert (row.before_status, row.after_status) == (base.definitions[0].attribution_status, "shared")
    markdown = render_markdown(_compare(base, after))
    assert "A new CTE" in markdown


def test_the_result_is_json(base: Profile) -> None:
    document = json.loads(json.dumps(result_to_dict(_compare(base, _read(base))), sort_keys=True))
    assert document["exit_code"] == 0 and document["schema_version"] == "2"
    assert document["costs"]["stages"][0]["delta"]["status"] == MEASURED


# -- REV-001: no noise band -> no verdict about noise -------------------------------------


def test_without_a_noise_band_no_stage_is_said_to_be_within_noise(base: Profile) -> None:
    """Neither profile carries a band: a delta of any size gets ``no noise band``, the
    one verdict that judges nothing (INV-3)."""
    no_band = unavailable("neither profile carries a noise band", "none", unit="ms")
    before = _read(dataclasses.replace(base, stages=dataclasses.replace(base.stages, noise_band_ms=no_band)))
    after = before
    generate = dataclasses.replace(after.stages.generate_sql_ms, value=after.stages.generate_sql_ms.value + 400000.0)
    after = _read(dataclasses.replace(before, stages=dataclasses.replace(before.stages, generate_sql_ms=generate)))
    comparison = _compare(before, after)
    costs = comparison.costs
    assert costs is not None and costs.noise_band_ms.status == UNAVAILABLE
    for stage in costs.stages:
        assert stage.verdict != WITHIN_NOISE and stage.verdict != ABOVE_NOISE, stage.name
        if stage.delta is not None:
            assert stage.verdict == NO_NOISE_BAND, stage.name
    moved = next(s for s in costs.stages if s.name == "generate_sql_ms")
    assert moved.delta is not None and moved.delta.value == 400000.0
    assert "no noise band" in render_markdown(comparison)
    # with a band the two verdicts are still reached
    tiny_band = Metric(20.0, MEASURED, "test", unit="ms")
    banded = _read(dataclasses.replace(before, stages=dataclasses.replace(before.stages, noise_band_ms=tiny_band)))
    banded_costs = _compare(banded, after).costs
    assert banded_costs is not None
    verdicts = {s.name: s.verdict for s in banded_costs.stages}
    assert verdicts["generate_sql_ms"] == ABOVE_NOISE and WITHIN_NOISE in verdicts.values()


def test_a_non_zero_share_delta_is_never_printed_as_zero_pp() -> None:
    """REV-002 in the compare tables: the mirror of the report's ``<0.001 %``."""
    assert _format(1e-9, "share") == "<0.001 pp"
    assert _format(-1e-9, "share") == ">-0.001 pp"
    assert _format(0.0, "share") == "+0 pp"
    assert _format(0.005, "share") == "+0.5 pp"
