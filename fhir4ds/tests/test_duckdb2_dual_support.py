"""
DuckDB 2.0 dual-support gates (FEATURE_DUCKDB2_DUAL_SUPPORT.md §2.3/§4).

Promoted from the investigation probe corpus
(/mnt/d/fhir4ds/.temp/duckdb2-upgrade/ — FINDINGS-2.md): every probe that
established dual-compatibility, pinned here so the D1 lambda migration
and the D2 runtime selection stay gated on BOTH DuckDB lines.

The suite is VERSION-ADAPTIVE: it asserts against the EXPECTED results
for whichever duckdb is installed (1.5.x or 2.0.x) and SKIPS on any
other version (the runtime selector also refuses those). CI runs it on
the 1.5.5 default leg and on the py3.11/duckdb-2.0 leg.
"""

from __future__ import annotations

import re

import duckdb
import pytest


def _major_minor() -> tuple[int, int]:
    m = re.match(r"^(\d+)\.(\d+)", duckdb.__version__ or "")
    return (int(m.group(1)), int(m.group(2))) if m else (0, 0)


pytestmark = pytest.mark.skipif(
    _major_minor() not in {(1, 5), (2, 0)},
    reason=f"dual-support gates target DuckDB 1.5/2.0 (running {duckdb.__version__})",
)


def test_lambda_syntax_matrix() -> None:
    """D1: `lambda x:` runs on BOTH lines; arrow only on 1.5."""
    con = duckdb.connect()
    # New syntax: universal.
    assert con.execute("SELECT list_transform([1,2,3], lambda x: x * 2)").fetchone()[0] == [2, 4, 6]
    assert con.execute("SELECT list_filter([1,2,3], lambda x: x % 2 = 0)").fetchone()[0] == [2]
    assert con.execute("SELECT list_apply([1,2], lambda x: x + 1)").fetchone()[0] == [2, 3]
    # Multi-param (list_reduce).
    assert con.execute("SELECT list_reduce([1,2,3], lambda x, y: x + y)").fetchone()[0] == 6
    # Nested lambdas.
    assert con.execute(
        "SELECT list_transform([[1,2],[3]], lambda a: list_transform(a, lambda b: b * 2))"
    ).fetchone()[0] == [[2, 4], [6]]
    # Arrow: 1.5 accepts, 2.0 rejects (the reason D1 exists).
    if _major_minor() == (1, 5):
        assert con.execute("SELECT list_transform([1], x -> x)").fetchone()[0] == [1]
    else:
        with pytest.raises(duckdb.Error, match="[Dd]eprecated lambda arrow"):
            con.execute("SELECT list_transform([1], x -> x)")
    con.close()


def test_emitted_macros_run_on_this_line() -> None:
    """The D1-migrated CQL macros register and evaluate (the surfaces that
    carried all 31 static arrow sites)."""
    import fhir4ds

    con = fhir4ds.create_connection()
    fhir4ds.register(con)
    row = con.execute(
        "SELECT "
        "AllTrue([true, true]), AnyTrue([false, true]), "
        "AllFalse([false]), AnyFalse([true, false]), "
        "Combine(['a', NULL, 'b']), CombineSep(['x','y'], '-'), "
        "GeometricMean([1.0, 4.0]), Product([2.0, 3.0]), "
        "First([3,1,2]), Last([3,1,2]), CQLListMode([1,1,2]), "
        "StdDev([2.0, 4.0, 4.0, 4.0, 5.0, 5.0, 7.0, 9.0])"
    ).fetchone()
    assert row[0] is True and row[1] is True
    assert row[2] is True and row[3] is True
    assert row[4] == "ab" and row[5] == "x-y"
    assert row[6] == pytest.approx(2.0) and row[7] == pytest.approx(6.0)  # geo-mean(1,4)=2
    assert row[8] == 3 and row[9] == 2 and row[10] == 1
    assert row[11] == pytest.approx(2.138089935299395)  # sample stddev
    con.close()


def test_json_equivalence_macros_lambda_bodies() -> None:
    """CQLNestedListEq* / CQLJsonEq* — the i -> CQLJsonEqElem sites."""
    import fhir4ds

    con = fhir4ds.create_connection()
    fhir4ds.register(con)
    eq = con.execute(
        "SELECT CQLNestedListEqElem("
        "TRY_CAST('[1, 2]' AS JSON[]), TRY_CAST('[1, 2]' AS JSON[]))"
    ).fetchone()[0]
    assert eq is True
    ne = con.execute(
        "SELECT CQLNestedListEqElem("
        "TRY_CAST('[1, 2]' AS JSON[]), TRY_CAST('[1, 3]' AS JSON[]))"
    ).fetchone()[0]
    assert ne is False
    con.close()


def test_viewdef_generator_emits_lambda_syntax_only() -> None:
    """D1: generated ViewDefinition SQL contains ZERO arrow lambdas."""
    from fhir4ds.viewdef.generator import SQLGenerator
    from fhir4ds.viewdef.parser import parse_view_definition

    vd = parse_view_definition(
        '{"resource":"Patient","select":[{"column":['
        '{"name":"id","path":"id","type":"string"},'
        '{"name":"phones","path":"telecom.value","type":"string","collection":true}'
        "]}]}"
    )
    sql = SQLGenerator(source_table="resources").generate(vd)
    assert re.search(r"\b\w+\s*->\s", sql) is None, "arrow lambda leaked into generated SQL"
    assert "lambda " in sql


def test_translator_lambdas_use_new_syntax() -> None:
    """D1 choke point: SQLLambda/SQLLambda2 render `lambda …:`."""
    from fhir4ds.cql.translator.types import SQLLambda, SQLLambda2, SQLRaw

    assert SQLLambda(param="x", body=SQLRaw("x IS NOT NULL")).to_sql() == "lambda x: x IS NOT NULL"
    assert SQLLambda2(params=["a", "b"], body=SQLRaw("a + b")).to_sql() == "lambda a, b: a + b"


def test_unnest_chain_primitives_match_expected() -> None:
    """FINDINGS-2 (a): the pipelined-unnest primitives (viewdef lowering)
    behave identically across lines — order-preserving zip, NULL slots,
    empty-array NULL casts."""
    con = duckdb.connect()
    # Zipped sequence keeps order; JSON scalars come back as JSON text
    # ('"x"'), the null element as JSON null ('null').
    rows = con.execute(
        "SELECT CAST(a AS VARCHAR), b FROM ("
        " SELECT UNNEST(TRY_CAST('[\"x\",\"y\",null]' AS JSON[])) AS a,"
        " UNNEST(range(1, 4)) AS b)"
    ).fetchall()
    assert rows == [('"x"', 1), ('"y"', 2), ("null", 3)]
    # NULL array → 0 rows; [] does not cast to NULL.
    assert con.execute("SELECT count(*) FROM (SELECT UNNEST(NULL::JSON[]))").fetchone()[0] == 0
    assert con.execute("SELECT TRY_CAST('[]' AS JSON[]) IS NULL").fetchone()[0] is False
    con.close()


def test_division_and_decimal_surfaces() -> None:
    """FINDINGS-2: `/` promotes to DOUBLE (4/0 = inf on both lines);
    DECIMAL transport casts unchanged."""
    con = duckdb.connect()
    from decimal import Decimal

    assert con.execute("SELECT 4 / 0 = 'Infinity'::DOUBLE").fetchone()[0] is True
    dec = con.execute(
        "SELECT CAST(1 AS DECIMAL(38,8)) + CAST(0.1 AS DECIMAL(38,8))"
    ).fetchone()[0]
    assert dec == Decimal("1.10000000")
    con.close()


def test_pin_matches_bundled_slots() -> None:
    """FHIR4-151: the duckdb pins and the bundled binaries must describe the
    same set of supported releases.

    Every version a pin admits must have a bundled engine for BOTH extensions
    (``fhir4ds.native_slots.SUPPORTED_SLOTS``), and every bundled engine must
    be admitted by a pin — a slot no pin can reach is dead weight in the wheel.
    Before this guard the 1.5.x pin was open-ended, so a future 1.5.7 would
    have installed with no binary for it."""
    import re
    from pathlib import Path as P

    from fhir4ds import native_slots

    repo = P(__file__).resolve().parents[2]
    pyproject = (repo / "pyproject.toml").read_text()
    pins = re.findall(r'"duckdb>=([\d.]+)(?:,<([\d.]+))?', pyproject)
    assert len(pins) == 4, pins  # base 1.5 line, base 2.0 line, [duckdb1], [duckdb2]

    def _triple(text: str) -> tuple[int, int, int]:
        parts = [int(x) for x in text.split(".")]
        while len(parts) < 3:
            parts.append(0)
        return (parts[0], parts[1], parts[2])

    for version, suffix in native_slots.SUPPORTED_SLOTS.items():
        admitted = any(
            _triple(lower) <= _triple(version) and (upper is None or _triple(version) < _triple(upper))
            for lower, upper in pins
        )
        assert admitted, f"DuckDB {version} has a bundled engine but no pin admits it"
        for extension in ("fhirpath", "cql"):
            bundle = repo / "fhir4ds" / extension / "duckdb" / "extensions" / f"{extension}{suffix}"
            assert bundle.exists(), f"pin admits DuckDB {version} but {bundle.name} is not bundled"

    # A pin capped at a patch boundary admits exactly one release when its
    # floor is the patch below the cap: that release must be a slot.
    for lower, upper in pins:
        if upper is None or upper.count(".") < 2:
            continue  # "<2" / "<2.0.2"-style series caps: covered above
        cap = _triple(upper)
        only = (cap[0], cap[1], cap[2] - 1)
        if _triple(lower) == only:
            assert f"{only[0]}.{only[1]}.{only[2]}" in native_slots.SUPPORTED_SLOTS, (
                f"pin >={lower},<{upper} admits only DuckDB {'.'.join(map(str, only))}, "
                "which has no bundled engine"
            )


class TestV2BundleSuffixStaging:
    """ext-2: DuckDB 2.x rejects LOAD of files without the
    ``.duckdb_extension`` suffix, so the wheel's ``.duckdb2_extension``
    bundle must be staged to the loadable name before LOAD."""

    def test_staged_load_path_renames_suffix(self, tmp_path):
        from fhir4ds.fhirpath.duckdb.extension import _staged_load_path

        bundle = tmp_path / "fhirpath.duckdb201_extension"
        bundle.write_bytes(b"payload-1")
        staged = _staged_load_path(bundle)
        # Content-keyed staged name: loadable suffix + per-bundle key so
        # distinct bundles never share a mutable cache slot.
        assert staged.name == "fhirpath.duckdb_extension"
        # per-bundle content-keyed directory isolates distinct bundles
        assert staged.parent.parent.name == "fhir4ds-ext-cache"
        assert len(staged.parent.name) == 16  # sha1[:16] content key
        assert staged.read_bytes() == b"payload-1"

    def test_staged_load_path_restages_on_content_change(self, tmp_path):
        from fhir4ds.fhirpath.duckdb.extension import _staged_load_path

        bundle = tmp_path / "fhirpath.duckdb201_extension"
        bundle.write_bytes(b"payload-1")
        first = _staged_load_path(bundle)
        assert first.read_bytes() == b"payload-1"
        bundle.write_bytes(b"payload-2-longer")
        second = _staged_load_path(bundle)
        assert second.read_bytes() == b"payload-2-longer"
        assert first != second  # different content keys → different slots

    def test_staged_load_path_repairs_same_size_corruption(self, tmp_path):
        """D10-EXPLORER (v0.0.26): the staged-copy validity check must be
        content-based, not size-based. A same-size corruption of the staged
        file previously passed the size check, was loaded by DuckDB (which
        only validates the ELF/trailer structure), and served corrupted
        native code with NO warning and no re-stage."""
        from fhir4ds.fhirpath.duckdb.extension import _staged_load_path

        bundle = tmp_path / "fhirpath.duckdb201_extension"
        payload = bytes(range(256)) * 64  # 16 KiB
        bundle.write_bytes(payload)
        staged = _staged_load_path(bundle)
        assert staged.read_bytes() == payload
        corrupt = bytearray(staged.read_bytes())
        corrupt[len(corrupt) // 2] ^= 0xFF  # same size, different content
        staged.write_bytes(bytes(corrupt))
        repaired = _staged_load_path(bundle)
        assert repaired == staged
        assert repaired.read_bytes() == payload  # re-staged from the bundle

    def test_staged_load_path_publishes_atomically(self, tmp_path, monkeypatch):
        """D10-EXPLORER (v0.0.26): the staged copy must be published via
        write-temp + atomic rename so a CONCURRENT register() in another
        process can never LOAD a half-written binary (observed live: parallel
        cold start hit "not a DuckDB extension / at least 512 bytes" and
        silently lost the native engine)."""
        import os

        from fhir4ds.fhirpath.duckdb import extension as fp_ext

        bundle = tmp_path / "fhirpath.duckdb201_extension"
        bundle.write_bytes(b"payload-atomic" * 1024)

        renames: list[str] = []
        real_replace = os.replace

        def _spy(src, dst):
            renames.append(os.path.basename(str(src)))
            return real_replace(src, dst)

        monkeypatch.setattr(fp_ext.os, "replace", _spy)
        staged = fp_ext._staged_load_path(bundle)
        assert staged.read_bytes() == b"payload-atomic" * 1024
        assert renames, "staged copy must be published via atomic os.replace"

    def test_bundle_filename_selector(self):
        """FHIR4-151: an exact supported release gets its bundle; every other
        release (dropped patches, newer patches, other lines) gets None."""
        from fhir4ds import native_slots
        from fhir4ds.cql.duckdb.extension import _bundled_extension_filename as cql_name
        from fhir4ds.fhirpath.duckdb.extension import _bundled_extension_filename as fp_name

        assert native_slots.suffix_for(duckdb.__version__) is not None, (
            f"the running DuckDB {duckdb.__version__} has no bundled engine; this test "
            "suite must run on a supported release"
        )
        assert fp_name() == "fhirpath" + native_slots.suffix_for(duckdb.__version__)
        assert cql_name() == "cql" + native_slots.suffix_for(duckdb.__version__)

    @pytest.mark.skipif(_major_minor() != (2, 0), reason="DuckDB 2.x made x / 0 and x % 0 raise")
    def test_cql_register_restores_cql_division_by_zero_semantics(self):
        """``fhir4ds.cql.duckdb.register`` is a documented registration path (the parity
        harness builds its desktop surface with it). DuckDB 2.x raises on division by zero;
        CQL defines ``x / 0`` and ``x mod 0`` as null (official fixture Modulo0By0), and
        ``fhir4ds.register`` restores that. This path used to skip the setting, so
        ``0 mod 0`` raised a InvalidInputException on every DuckDB 2.x connection registered
        through it."""
        from fhir4ds.cql.duckdb import register

        con = duckdb.connect(config={"allow_unsigned_extensions": True})
        register(con)
        assert con.execute("select current_setting('error_on_division_by_zero')").fetchone()[0] is False
        assert con.execute("select 0 % 0").fetchone()[0] is None
        # ...and it rejects the `->` lambda, which every browser connection re-enables
        # (web/*/src/lib/duckdb-wasm.ts). Desktop and browser must accept the same SQL.
        assert con.execute("select list_filter([1, 2, 3], x -> x > 1)").fetchone()[0] == [2, 3]

    @pytest.mark.skipif(_major_minor() != (2, 0), reason="native LOAD only on the 2.0 leg")
    def test_register_loads_native_engine_on_2_0(self):
        from fhir4ds.fhirpath.duckdb import register_fhirpath

        con = duckdb.connect(config={"allow_unsigned_extensions": True})
        assert register_fhirpath(con) is True
        row = con.execute(
            """SELECT fhirpath_text(
                '{"resourceType":"Patient","id":"p1","name":[{"given":["Alice"]}]}',
                'name.given.first()')"""
        ).fetchone()
        assert row[0] == "Alice"
