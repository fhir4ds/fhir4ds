"""QA-12-002 — a manifest's view stem is read inside the documented error family.

`run_sql`'s manifest route resolves every stem to `<stem>.json` (and every SQLQuery stem to
`sqlqueries/<stem>.json`). A missing or unparseable file used to leak `FileNotFoundError` /
`json.JSONDecodeError` out of `run_sql` — outside the family its docstring promises, and
inconsistent with the sibling faults on the same route (a stem that is not a ViewDefinition was
already a typed `ParseError`). Every file read now goes through
`viewdef.runner._read_text_file` / `_read_json_file` / `_load_view_definition_file`, which name the
file in a `viewdef.ParseError`.

`duckdb_con` is the shared in-memory connection fixture (`conftest.py`).
"""

from __future__ import annotations

import json

import pytest

from ...viewdef.errors import ParseError as ViewdefParseError
from ...viewdef.errors import SQLOnFHIRError
from ..dispatch import run_sql


class TestManifestRouteErrorFamily:
    """A missing or malformed view stem is a typed fault, like its siblings."""

    def _manifest(self, tmp_path, *, stem_body=None):
        manifest = tmp_path / "manifest.json"
        manifest.write_text(json.dumps({
            "schema": "demo",
            "views": {"missing": {}},
            "queries": {},
        }), encoding="utf-8")
        if stem_body is not None:
            (tmp_path / "missing.json").write_text(stem_body, encoding="utf-8")
        return manifest

    def test_missing_view_stem_is_typed(self, duckdb_con, tmp_path):
        manifest = self._manifest(tmp_path)
        with pytest.raises(SQLOnFHIRError) as exc:
            run_sql(duckdb_con, manifest)
        assert "missing.json" in str(exc.value)

    def test_malformed_view_stem_is_typed(self, duckdb_con, tmp_path):
        manifest = self._manifest(tmp_path, stem_body="{nope")
        with pytest.raises(SQLOnFHIRError) as exc:
            run_sql(duckdb_con, manifest)
        assert "missing.json" in str(exc.value)
        assert isinstance(exc.value, ValueError)

    def test_the_viewdef_parse_error_class_is_kept(self, duckdb_con, tmp_path):
        """The sibling route's class is ``viewdef.ParseError``; a bad stem keeps it."""
        manifest = self._manifest(tmp_path, stem_body="[]")
        with pytest.raises(ViewdefParseError):
            run_sql(duckdb_con, manifest)
