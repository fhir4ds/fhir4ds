"""WP-70: the testpaths sweep is sharded from the collected set, never from a list.

``scripts/shard_testpaths.py`` is covered as a unit: the deal must be exact
and balanced, an unrecorded test must still be dealt, and the coverage check
must fail on a missing, an unexpected and a duplicated id.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


def _load(name: str):
    spec = importlib.util.spec_from_file_location(name, REPO_ROOT / "scripts" / f"{name}.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


shard = _load("shard_testpaths")
plugin = _load("shard_durations_plugin")


def _ids(*files: tuple[str, int]) -> list[str]:
    return [f"{path}::test_{n}" for path, count in files for n in range(count)]


def _shard_files(ids, durations, count):
    return [shard.plan_files(ids, durations, count, i)["files"] for i in range(count)]


def _write(path: Path, lines: list[str]) -> str:
    path.write_text("".join(f"{line}\n" for line in lines))
    return str(path)


def test_every_collected_file_is_dealt_exactly_once():
    ids = _ids(("a/test_a.py", 30), ("a/test_b.py", 5), ("b/test_c.py", 12), ("b/test_d.py", 1), ("c/test_e.py", 9))
    durations = dict.fromkeys(ids, 1.0)
    for count in (1, 2, 3, 7):
        shards = _shard_files(ids, durations, count)
        dealt = sorted(path for files in shards for path in files)
        assert dealt == sorted({shard.file_of(n) for n in ids})
        assert len(dealt) == len(set(dealt))


def test_a_test_without_a_recorded_duration_is_charged_the_default_and_still_dealt():
    recorded = _ids(("a/test_old.py", 10))
    fresh = _ids(("a/test_new.py", 4))
    durations = dict.fromkeys(recorded, 2.0)
    result = shard.plan_files(recorded + fresh, durations, 2, 0)
    stats = result["stats"]
    assert stats["tests_without_duration"] == 4
    assert stats["default_test_seconds"] == 2.0
    other = shard.plan_files(recorded + fresh, durations, 2, 1)["files"]
    assert sorted(result["files"] + other) == ["a/test_new.py", "a/test_old.py"]


def test_the_default_is_the_ninetieth_percentile_of_recorded_durations():
    durations = {f"t.py::test_{n}": float(n) for n in range(1, 101)}
    assert shard.default_test_seconds(durations) == pytest.approx(90.0)
    with pytest.raises(SystemExit, match="duration table is empty"):
        shard.default_test_seconds({"t.py::test_a": 0.0})


def test_heavy_files_are_spread_so_no_shard_carries_two_of_the_heaviest():
    ids = _ids(("h1.py", 1), ("h2.py", 1), ("h3.py", 1), ("light.py", 50))
    durations = dict.fromkeys(ids, 0.01)
    for heavy in ("h1.py", "h2.py", "h3.py"):
        durations[f"{heavy}::test_0"] = 100.0
    shards = _shard_files(ids, durations, 3)
    homes = [next(i for i, files in enumerate(shards) if heavy in files) for heavy in ("h1.py", "h2.py", "h3.py")]
    assert len(set(homes)) == 3
    loads = [shard.plan_files(ids, durations, 3, i)["stats"]["weight_seconds"] for i in range(3)]
    assert max(loads) - min(loads) <= 0.5


def test_the_plan_is_deterministic_and_reports_the_heaviest_file():
    ids = _ids(("a.py", 20), ("b.py", 20), ("c.py", 3))
    durations = dict.fromkeys(ids, 1.0)
    durations["c.py::test_0"] = 500.0
    first = shard.plan_files(ids, durations, 4, 1)
    assert first == shard.plan_files(list(reversed(ids)), durations, 4, 1)
    stats = first["stats"]
    assert stats["heaviest_file"] == "c.py"
    assert stats["heaviest_file_seconds"] == pytest.approx(502.0)
    assert stats["tests_total"] == 43 and stats["files_total"] == 3


def test_an_index_outside_the_range_is_refused():
    with pytest.raises(SystemExit, match="index must be in"):
        shard.plan_files(_ids(("a.py", 1)), {"a.py::test_0": 1.0}, 3, 3)


def test_check_passes_only_when_the_union_is_the_whole_set_once(tmp_path, capsys):
    whole = _ids(("a.py", 2), ("b.py", 1))
    whole_file = _write(tmp_path / "whole.txt", whole)
    first = _write(tmp_path / "s1.txt", whole[:2])
    second = _write(tmp_path / "s2.txt", whole[2:])
    assert shard.main(["check", "--whole", whole_file, "--shard", first, second]) == 0
    capsys.readouterr()

    missing = _write(tmp_path / "missing.txt", whole[:2])
    assert shard.main(["check", "--whole", whole_file, "--shard", missing]) == 1
    duplicated = _write(tmp_path / "dup.txt", whole[1:])
    assert shard.main(["check", "--whole", whole_file, "--shard", first, duplicated]) == 1
    alien = _write(tmp_path / "alien.txt", whole + ["z.py::test_x"])
    assert shard.main(["check", "--whole", whole_file, "--shard", first, second, alien]) == 1
    err = capsys.readouterr().err
    assert err.count("SWEEP COVERAGE BROKEN") == 3


def test_collect_ids_runs_a_real_collection_with_no_path(tmp_path, monkeypatch):
    (tmp_path / "test_probe.py").write_text(
        "import pytest\n\n@pytest.mark.parametrize('n', [1, 2])\ndef test_case(n):\n    pass\n"
    )
    (tmp_path / "pytest.ini").write_text("[pytest]\naddopts = -v\n")
    monkeypatch.chdir(tmp_path)
    assert shard.collect_ids(sys.executable) == ["test_probe.py::test_case[1]", "test_probe.py::test_case[2]"]

    monkeypatch.setattr(shard, "COLLECT_ADDOPTS", "--unknown-option")
    with pytest.raises(SystemExit, match="collection failed"):
        shard.collect_ids(sys.executable)


def test_the_plugin_records_only_the_call_phase_of_tests_that_ran(tmp_path, monkeypatch):
    import pytest as real_pytest

    (tmp_path / "test_recorded.py").write_text(
        "import time, pytest\n"
        "def test_passes():\n    time.sleep(0.05)\n"
        "@pytest.mark.skip(reason='did not run')\n"
        "def test_skipped():\n    pass\n"
        "@pytest.fixture\n"
        "def slow():\n    time.sleep(0.2)\n    return 1\n"
        "def test_setup_is_not_the_call(slow):\n    assert slow == 1\n"
    )
    out = tmp_path / "durations.json"
    # The recorded key is pytest's node id, which is relative to the rootdir.
    # Pin the rootdir and the config file to the temp directory so the ids do
    # not depend on where this machine keeps its temp directory: with the
    # repository as rootdir and a temp directory outside it, the same ids
    # come back with a path prefix (seen on one machine, WP-70 review).
    (tmp_path / "pytest.ini").write_text("[pytest]\n")
    monkeypatch.syspath_prepend(str(REPO_ROOT / "scripts"))
    monkeypatch.chdir(tmp_path)
    code = real_pytest.main(
        [str(tmp_path / "test_recorded.py"), "-p", "shard_durations_plugin", f"--durations-out={out}",
         "--rootdir", str(tmp_path), "-c", str(tmp_path / "pytest.ini"),
         "-q", "-p", "no:cacheprovider", "-o", "addopts="]
    )
    assert code == 0
    recorded = json.loads(out.read_text())
    assert sorted(recorded) == [
        "test_recorded.py::test_passes",
        "test_recorded.py::test_setup_is_not_the_call",
    ]
    assert recorded["test_recorded.py::test_setup_is_not_the_call"] < 0.1 < 0.2, "the 0.2 s setup must not be charged to the call"


def test_a_worker_session_does_not_write_the_table(tmp_path, monkeypatch):
    out = tmp_path / "durations.json"

    class Config:
        workerinput = {"workerid": "gw0"}

        @staticmethod
        def getoption(name, default=None):
            return str(out)

    class Session:
        config = Config()

    monkeypatch.setattr(plugin, "_durations", {"a.py::test_x": 1.0})
    plugin.pytest_sessionfinish(Session(), 0)
    assert not out.exists()


def test_a_zero_record_is_read_as_unrecorded(tmp_path):
    table = tmp_path / "durations.json"
    table.write_text(json.dumps({"a.py::test_a": 0.0, "a.py::test_b": 2.5, "a.py::test_c": -1}))
    assert shard.read_durations(table) == {"a.py::test_b": 2.5}


def test_the_recorded_table_deals_the_recorded_run_exactly_once():
    table = shard.read_durations(REPO_ROOT / ".github" / "test-durations.json")
    assert table, "an empty table is refused by plan"
    ids = sorted(table)
    files = {shard.file_of(n) for n in ids}
    for count in (6, 12, 16):
        dealt = sorted(path for files_of_shard in _shard_files(ids, table, count) for path in files_of_shard)
        assert dealt == sorted(files)
        assert len(dealt) == len(set(dealt))
