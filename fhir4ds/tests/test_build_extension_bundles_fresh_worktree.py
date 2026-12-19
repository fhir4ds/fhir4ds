"""`scripts/build_extension_bundles.py` must refuse what a FRESH worktree lacks.

Found the hard way (AMUX-295, 2026-12-18): in a new worktree the duckdb submodule
directory is empty and `extension-ci-tools` (untracked) is absent. The script ran
`git -C <empty dir> checkout v<abi>`, which resolved to the ENCLOSING worktree and
detached it onto a DuckDB commit; once the submodule was populated, the build failed
with only `build FAILED`, because the Makefile's stop carries no `error:` line.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from fhir4ds.tests.test_build_extension_bundles_dirty_tree import (
    SLOT_ABI,
    _git,
    _load_script,
    _slot,
)

TOOLS_MAKEFILE = Path("extensions/demo/extension-ci-tools/makefiles/duckdb_extension.Makefile")
MAKE_STOP = "make: *** No rule to make target 'release'.  Stop.\n"


def _add_tools(repo: Path, body: str = "# stand-in\n") -> None:
    makefile = repo / TOOLS_MAKEFILE
    makefile.parent.mkdir(parents=True, exist_ok=True)
    makefile.write_text(body)


@pytest.fixture()
def fake_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A prepared repository: extension, populated duckdb stand-in with the ABI tag.

    Returns (module, repo, submodule, runs). The real Makefile is not under test,
    so `make` is replaced by a recorder that answers with a Makefile stop unless a
    test installs its own answer.
    """
    repo = tmp_path / "repo"
    ext = repo / "extensions" / "demo"
    (ext / "src").mkdir(parents=True)
    (ext / "Makefile").write_text("include extension-ci-tools/makefiles/duckdb_extension.Makefile\n")
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "tests@example.com")
    _git(repo, "config", "user.name", "fhir4ds tests")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    _git(repo, "checkout", "-q", "-b", "feature/work")
    _add_tools(repo)

    submodule = ext / "duckdb"
    submodule.mkdir()
    _git(submodule, "init", "-q")
    _git(submodule, "config", "user.email", "tests@example.com")
    _git(submodule, "config", "user.name", "fhir4ds tests")
    (submodule / "CMakeLists.txt").write_text("# duckdb stand-in\n")
    _git(submodule, "add", "-A")
    _git(submodule, "commit", "-q", "-m", "sub")
    _git(submodule, "tag", f"v{SLOT_ABI}")

    module = _load_script()
    monkeypatch.setattr(module, "REPO_ROOT", repo)
    monkeypatch.setattr(module, "embedded_stamp", lambda _path: SLOT_ABI)
    # Where the script installs a built bundle.
    _slot(module).path.parent.mkdir(parents=True)

    runs: list[list[str]] = []
    real_run = subprocess.run
    answer = {"make": lambda cmd: subprocess.CompletedProcess(cmd, 2, stdout="", stderr=MAKE_STOP)}

    def spy(cmd, *args, **kwargs):
        runs.append([str(part) for part in cmd])
        if cmd[0] == "make":
            return answer["make"](cmd)
        return real_run(cmd, *args, **kwargs)

    monkeypatch.setattr(module.subprocess, "run", spy)
    return module, repo, submodule, runs, answer


def _empty(submodule: Path) -> None:
    """Leave the submodule directory empty, as a fresh worktree has it."""
    for entry in list(submodule.iterdir()):
        entry.rename(submodule.parent / f"moved-away-{entry.name}")
    assert list(submodule.iterdir()) == []
    # The trap: `git -C <empty dir>` resolves to the ENCLOSING repository.
    assert _git(submodule, "rev-parse", "--show-toplevel") == str(submodule.parent.parent.parent)


def test_unpopulated_submodule_is_refused_and_the_worktree_stays_on_its_branch(fake_repo):
    module, repo, submodule, runs, _answer = fake_repo
    _empty(submodule)
    head_before = _git(repo, "log", "-1", "--format=%H %D")

    assert module.build_one(_slot(module), dry_run=False) is False

    assert not any("checkout" in cmd for cmd in runs), runs
    assert not any(cmd[0] == "make" for cmd in runs), runs
    assert _git(repo, "log", "-1", "--format=%H %D") == head_before
    assert _git(repo, "branch", "--show-current") == "feature/work"


def test_unpopulated_submodule_refusal_names_the_submodule_command(fake_repo, capsys):
    module, repo, submodule, runs, _answer = fake_repo
    _empty(submodule)

    assert module.build_one(_slot(module), dry_run=False) is False

    out = capsys.readouterr().out
    assert "refusing to build: extensions/demo/duckdb is not a populated submodule checkout" in out
    assert "git submodule update --init extensions/demo/duckdb" in out
    assert "Nothing was touched." in out
    assert out.count("refusing to build") == 1
    assert not any("checkout" in cmd for cmd in runs), runs


def test_missing_build_tools_are_refused_with_their_location(fake_repo, capsys):
    module, repo, _submodule, runs, _answer = fake_repo
    (repo / TOOLS_MAKEFILE).unlink()

    assert module.build_one(_slot(module), dry_run=False) is False

    out = capsys.readouterr().out
    assert f"refusing to build: {TOOLS_MAKEFILE} is missing" in out
    assert "untracked" in out and "fresh worktree" in out
    assert "copy extensions/demo/extension-ci-tools" in out
    assert not any("checkout" in cmd for cmd in runs), runs
    assert not any(cmd[0] == "make" for cmd in runs), runs


def test_both_missing_are_both_reported(fake_repo, capsys):
    module, repo, submodule, _runs, _answer = fake_repo
    _empty(submodule)
    (repo / TOOLS_MAKEFILE).unlink()

    assert module.build_one(_slot(module), dry_run=False) is False

    assert capsys.readouterr().out.count("refusing to build") == 2


def test_failed_make_prints_the_log_tail_even_without_an_error_line(fake_repo, capsys):
    module, repo, _submodule, _runs, _answer = fake_repo

    assert module.build_one(_slot(module), dry_run=False) is False

    out = capsys.readouterr().out
    assert "build FAILED; last lines of the make log" in out
    assert "No rule to make target 'release'" in out  # the line make actually printed
    assert "error:" not in out


def test_failed_build_keeps_makes_message_ahead_of_a_long_compiler_log(fake_repo, capsys):
    module, repo, _submodule, _runs, answer = fake_repo
    answer["make"] = lambda cmd: subprocess.CompletedProcess(
        cmd,
        2,
        stdout="\n".join(f"[ 12%] Building CXX object x{i}.o" for i in range(200)),
        stderr="make: *** [release] Error 1\n",
    )

    assert module.build_one(_slot(module), dry_run=False) is False

    out = capsys.readouterr().out
    assert "make: *** [release] Error 1" in out  # make's message survives the long stdout
    assert "Building CXX object x199.o" in out
    assert "Building CXX object x0.o" not in out


def test_prepared_repository_reaches_the_build_and_installs_the_bundle(fake_repo):
    module, repo, _submodule, runs, answer = fake_repo
    slot = _slot(module)
    # Leave the submodule on a commit that is NOT the build tag, so the restore
    # is visible.
    submodule = repo / "extensions/demo/duckdb"
    (submodule / "second.txt").write_text("2\n")
    _git(submodule, "add", "-A")
    _git(submodule, "commit", "-q", "-m", "second")

    def make(cmd, *args, **kwargs):
        runs.append([str(part) for part in cmd])
        artifact = repo / "extensions/demo/build/release/extension/demo/demo.duckdb_extension"
        artifact.parent.mkdir(parents=True, exist_ok=True)
        artifact.write_bytes(b"bundle")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    answer["make"] = make

    assert module.build_one(slot, dry_run=False) is True

    assert any(cmd[0] == "make" for cmd in runs), runs
    assert slot.path.read_bytes() == b"bundle"
    # The submodule is back on the commit it started from.
    assert _git(submodule, "log", "-1", "--format=%s") == "second"


def test_dry_run_reports_the_refusal_and_still_prints_the_plan(fake_repo, capsys):
    module, repo, submodule, runs, _answer = fake_repo
    _empty(submodule)

    assert module.build_one(_slot(module), dry_run=True) is True

    out = capsys.readouterr().out
    assert "a real build would be refused" in out
    assert "git submodule update --init extensions/demo/duckdb" in out
    assert "[dry run] no build performed" in out
    assert "(not populated)" in out
    assert not any("checkout" in cmd for cmd in runs), runs
