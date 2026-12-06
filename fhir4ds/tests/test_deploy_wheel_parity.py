"""The deploy scripts must COMPARE the deployed wheel copies, not print digests.

REV-P-002: both scripts emitted ``== md5 parity ==`` followed by ``md5sum <source>
<copy>...`` and then ``echo OK`` / exit 0. Nothing compared anything, so a copy
that differed from the built wheel - or a truncated one - shipped green, and the
operator had to eyeball hex. That is the 0.0.27 "app built over the wrong wheel"
failure at the byte level: the app boots and micropip then installs a wheel that
was never tested.

The comparison lives in ``scripts/lib/wheel_parity.sh`` so it has ONE
implementation and can be exercised here without a Vite build (the deploy scripts
build first; a test cannot afford that).
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
HELPER = REPO_ROOT / "scripts" / "lib" / "wheel_parity.sh"
DEPLOY_SCRIPTS = (
    REPO_ROOT / "scripts" / "deploy_cleanroom_app.sh",
    REPO_ROOT / "scripts" / "deploy_viewing_room_app.sh",
)
WHEEL = "fhir4ds_v2-0.0.28-py3-none-any.whl"


def _run(source: Path, *targets: Path) -> subprocess.CompletedProcess[str]:
    quoted = " ".join(f'"{t}"' for t in targets)
    script = f'. "{HELPER}" && verify_wheel_parity "{source}" {quoted}'
    return subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, check=False
    )


def _deploy(tmp_path: Path, payload: bytes, *copies: str) -> Path:
    """A source wheel plus the copies a deploy places (root and assets/)."""
    source = tmp_path / "dist" / WHEEL
    source.parent.mkdir(parents=True, exist_ok=True)
    source.write_bytes(payload)
    target = tmp_path / "target"
    for name in copies:
        path = target / name / WHEEL if name != "" else target / WHEEL
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
    return source


def test_matching_copies_pass(tmp_path: Path) -> None:
    payload = b"PK\x03\x04" + b"wheel-bytes" * 8
    source = _deploy(tmp_path, payload, "", "assets")
    result = _run(source, tmp_path / "target")
    assert result.returncode == 0, result.stderr
    assert "OK" in result.stdout


def test_a_differing_copy_fails_and_names_the_path(tmp_path: Path) -> None:
    payload = b"PK\x03\x04" + b"wheel-bytes" * 8
    source = _deploy(tmp_path, payload, "", "assets")
    # Truncate the assets/ copy: the exact shape of a broken deploy.
    broken = tmp_path / "target" / "assets" / WHEEL
    broken.write_bytes(payload[:10])
    result = _run(source, tmp_path / "target")
    assert result.returncode != 0
    assert "WHEEL MD5 MISMATCH" in result.stderr
    assert str(broken) in result.stderr


def test_a_missing_copy_fails_and_names_the_path(tmp_path: Path) -> None:
    source = _deploy(tmp_path, b"PK\x03\x04ok", "assets")
    result = _run(source, tmp_path / "target")
    assert result.returncode != 0
    assert f"{tmp_path / 'target' / WHEEL} (missing)" in result.stderr


def test_every_deploy_script_compares_parity() -> None:
    """Both scripts call the one helper; neither prints digests and hopes."""
    for script in DEPLOY_SCRIPTS:
        text = script.read_text(encoding="utf-8")
        assert "scripts/lib/wheel_parity.sh" in text, script.name
        assert "verify_wheel_parity" in text, script.name
        # The print-only block must not come back.
        assert "md5sum web/" not in text, script.name


@pytest.mark.parametrize("script", DEPLOY_SCRIPTS, ids=lambda p: p.name)
def test_the_script_syntax_checks(script: Path) -> None:
    result = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True, check=False)
    assert result.returncode == 0, result.stderr
