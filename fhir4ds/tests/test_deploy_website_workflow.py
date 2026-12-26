"""The website deploys for every state of main, and what it deploys advertises
the release (FHIR4-196).

The v0.0.30 release reached main on 2026-12-15 and the site still showed
v0.0.29 nine days later: ``deploy-website.yml`` fired only on a path filter
the release merge did not match, and nothing anywhere compared the deployed
landing page with the version the repo releases. Joel's decision (2026-12-26):
deploy on EVERY push to main, plus a deployed-version check.

This module asserts the workflow's SHAPE (it only runs on main, so a PR can
prove the YAML and the checker, not a deployment) and unit-tests the checker
script ``scripts/check_deployed_site_version.py`` end to end with injected
HTML and fetchers.
"""

from __future__ import annotations

import importlib.util
import sys
from html import escape
from pathlib import Path

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "deploy-website.yml"
SCRIPT = REPO_ROOT / "scripts" / "check_deployed_site_version.py"


def workflow() -> dict:
    data = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    # PyYAML parses the bare ``on`` key as boolean True (YAML 1.1); GitHub's own
    # parser reads it as the string. Accept either spelling.
    if True in data:
        data["on"] = data[True]
    return data


def _load_script():
    spec = importlib.util.spec_from_file_location("check_deployed_site_version", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    try:
        spec.loader.exec_module(module)
    finally:
        sys.modules.pop(spec.name, None)
    return module


def badge_html(version: str) -> str:
    return (
        "<body><main>Modern healthcare data</main>"
        f'<span class="versionBadge_xYz1">v{escape(version)}</span>'
        "</body>"
    )


# -- the workflow's shape (FHIR4-196, Joel: option 1) ----------------------------


def test_the_site_deploys_on_every_push_to_main_with_no_path_filter():
    """The defect itself: a release that touches no ``web/**`` path must still
    deploy (v0.0.30 sat undeployed for nine days behind this filter)."""
    push = workflow()["on"]["push"]
    assert push == {"branches": ["main"]}, "the push trigger must carry no path filter"


def test_manual_dispatch_still_exists():
    assert "workflow_dispatch" in workflow()["on"]


def test_the_built_landing_page_is_checked_against_the_release_version():
    steps = workflow()["jobs"]["build"]["steps"]
    run_steps = [s.get("run", "") for s in steps]
    assert "python scripts/check_deployed_site_version.py built web/website/build/index.html" in run_steps, (
        "the build job must compare the built landing page's badge with the release"
    )


def test_the_deployed_landing_page_is_polled_after_the_deploy():
    jobs = workflow()["jobs"]
    deploy_outputs = jobs["deploy"].get("outputs") or {}
    assert "page_url" in deploy_outputs, "the deploy job must expose its page URL"
    verify = jobs.get("verify")
    assert verify is not None and verify["needs"] == "deploy"
    run_steps = [s.get("run", "") for s in verify["steps"]]
    assert any("check_deployed_site_version.py live" in r for r in run_steps), (
        "a job after the deploy must compare the DEPLOYED page with the release"
    )


# -- the checker script ----------------------------------------------------------


def test_the_release_version_comes_from_pyproject():
    """The source of truth is ``pyproject.toml``'s [project] version: the one
    value the release flow moves, and the value test_version.py already pins
    every other release surface (PRODUCT_VERSION included) to."""
    script = _load_script()
    assert script.release_version(REPO_ROOT) == script.pyproject_version(REPO_ROOT)


def test_the_badge_version_is_read_out_of_the_built_html():
    script = _load_script()
    assert script.badge_version(badge_html("0.0.31")) == "0.0.31"
    assert script.badge_version("<html><body>no badge here</body></html>") is None


def test_a_matching_built_page_passes_and_a_stale_one_fails(tmp_path, capsys):
    script = _load_script()
    page = tmp_path / "index.html"
    page.write_text(badge_html(script.release_version(REPO_ROOT)), encoding="utf-8")
    script.check_built(page, REPO_ROOT)  # no exception
    stale = tmp_path / "stale.html"
    stale.write_text(badge_html("0.0.0.1"), encoding="utf-8")
    with pytest.raises(SystemExit) as raised:
        script.check_built(stale, REPO_ROOT)
    assert raised.value.code == 1
    assert "0.0.0.1" in capsys.readouterr().err


def test_the_live_check_polls_until_the_deployed_page_catches_up():
    """Pages propagation is asynchronous: the first fetch may still serve the
    previous release, so the check polls (bounded) instead of failing at once."""
    script = _load_script()
    expected = script.release_version(REPO_ROOT)
    answers = iter([badge_html("0.0.30"), badge_html(expected)])
    seen = script.check_live("https://example.test", expected, attempts=5, delay=0, fetch=lambda url: next(answers))
    assert seen == expected


def test_the_live_check_fails_when_the_deployed_page_never_shows_the_release(capsys):
    script = _load_script()
    with pytest.raises(SystemExit) as raised:
        script.check_live(
            "https://example.test",
            script.release_version(REPO_ROOT),
            attempts=3,
            delay=0,
            fetch=lambda url: badge_html("0.0.30"),
        )
    assert raised.value.code == 1
    assert "stale" in capsys.readouterr().err


def test_the_text_fallback_reads_only_the_project_tables_version(tmp_path):
    """The Python 3.10 fallback parser is scoped: another table's ``version``
    line (a tool's, a dependency's) must never satisfy the release lookup."""
    script = _load_script()
    # [project] carries NO version while another table does
    other = tmp_path / "pyproject.toml"
    other.write_text(
        '[project]\nname = "x"\n\n[tool.something]\nversion = "9.9.9"\n\n'
        '[[tool.other]]\nversion = "8.8.8"\n',
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="no \\[project\\] version"):
        script._version_from_text_fallback(other.read_text(encoding="utf-8"))
    good = tmp_path / "pyproject.toml"
    good.write_text(
        '[project]\nname = "x"\nversion = "1.2.3"\n\n[tool.something]\nversion = "9.9.9"\n',
        encoding="utf-8",
    )
    assert script._version_from_text_fallback(good.read_text(encoding="utf-8")) == "1.2.3"


def test_a_transient_network_error_is_absorbed_into_the_poll_budget():
    """The live check treats a failed fetch as 'not yet', not as a verdict: the
    poll budget absorbs it and the check passes once the page answers."""
    script = _load_script()
    expected = script.release_version(REPO_ROOT)
    answers: list = [OSError("connection reset"), badge_html(expected)]

    def flaky(url: str) -> str:
        item = answers.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    seen = script.check_live("https://example.test", expected, attempts=5, delay=0, fetch=flaky)
    assert seen == expected
