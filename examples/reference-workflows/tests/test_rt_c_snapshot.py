import ast
import hashlib
import json
from pathlib import Path

import pytest
from rt_c.snapshot import verify_snapshot


def test_snapshot_verification_detects_changes(tmp_path):
    clinical = tmp_path / "clinical"
    clinical.mkdir()
    resource = clinical / "example.json"
    resource.write_text('{"resourceType":"Bundle","entry":[]}')
    manifest = {
        "files": {
            "clinical/example.json": {"sha256": hashlib.sha256(resource.read_bytes()).hexdigest()}
        }
    }
    (tmp_path / "manifest.json").write_text(json.dumps(manifest))
    assert verify_snapshot(tmp_path) == manifest
    extra = clinical / "extra.json"
    extra.write_text("{}")
    with pytest.raises(ValueError, match="inventory"):
        verify_snapshot(tmp_path)
    extra.unlink()
    resource.write_text("{}")
    with pytest.raises(ValueError, match="digest"):
        verify_snapshot(tmp_path)
    resource.unlink()
    with pytest.raises(ValueError, match="inventory"):
        verify_snapshot(tmp_path)


def test_rt_c_uses_public_product_names():
    root = Path(__file__).resolve().parents[1] / "rt_c"
    offenders = []
    for path in sorted(root.glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text())):
            if (
                isinstance(node, ast.ImportFrom)
                and node.module
                and node.module.split(".")[0] == "fhir4ds"
            ):
                offenders.extend(
                    (path.name, name.name) for name in node.names if name.name.startswith("_")
                )
            if isinstance(node, ast.Import):
                offenders.extend(
                    (path.name, name.name)
                    for name in node.names
                    if name.name.startswith("fhir4ds._") or "._" in name.name
                )
    assert offenders == []
