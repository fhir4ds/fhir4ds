"""``fhir4ds.bulk_insert``: one row-write path, the fastest writer for the batch.

Every test that writes a batch runs twice on DuckDB 2.x: once through the
native appender and once through the prepared statement (the path every DuckDB
1.x takes, and the one small batches take everywhere). On DuckDB 1.x the
appender cases skip and the rest still run, so the suite is green on the
default pin.

A test meant to exercise the appender writes at least ``_APPENDER_MIN_ROWS``
rows; below that the appender is slower and the prepared statement is used.
"""

from __future__ import annotations

import datetime
import decimal
import re
from pathlib import Path
from typing import Any

import duckdb
import pytest

from fhir4ds import bulk_insert
from fhir4ds.bulk_insert import insert_rows, supports_native_appender

APPENDER_AVAILABLE = supports_native_appender()
requires_appender = pytest.mark.skipif(
    not APPENDER_AVAILABLE, reason="the DuckDB native appender exists on 2.x only"
)

both_paths = pytest.mark.parametrize(
    "native",
    [
        pytest.param(True, marks=requires_appender, id="appender"),
        pytest.param(False, id="prepared-statement"),
    ],
    indirect=True,
)

#: One value of every kind the bulk sites write.
ROWS: list[tuple[Any, ...]] = [
    (1, "plain", decimal.Decimal("1.5"), datetime.datetime(2024, 1, 2, 3, 4, 5), True, '{"a": 1}'),
    (2, None, decimal.Decimal("-0.25"), None, False, None),
    (
        3,
        "unicode ✓ 'quote' \"dq\"",
        decimal.Decimal("12345678901234.12345678"),
        datetime.datetime(1999, 12, 31, 23, 59, 59, 999000),
        True,
        "[]",
    ),
    (4, "7", decimal.Decimal("3"), datetime.datetime(2024, 1, 2, 3, 4, 5), True, None),
]

DDL = (
    "CREATE TABLE {name} (id BIGINT, note VARCHAR, amount DECIMAL(38,8), "
    "seen_at TIMESTAMP, flag BOOLEAN, doc JSON)"
)


@pytest.fixture
def con() -> Any:
    connection = duckdb.connect()
    yield connection
    connection.close()


@pytest.fixture
def native(request: Any) -> bool:
    """Which path the test asked for (``both_paths``)."""
    return request.param is True


@pytest.fixture
def write(monkeypatch: pytest.MonkeyPatch, native: bool) -> Any:
    """``insert_rows`` pinned to one path, whatever DuckDB is running."""
    monkeypatch.setattr(bulk_insert, "supports_native_appender", lambda: native)
    return insert_rows


def digest(con: Any, table: str) -> tuple[Any, ...]:
    """Row count and a content hash of the whole table, independent of row order."""
    return con.execute(
        f"SELECT count(*), md5(coalesce(string_agg(t::VARCHAR, chr(10) ORDER BY t::VARCHAR), '')) "
        f"FROM {table} t"
    ).fetchone()


def test_supports_native_appender_follows_the_version(monkeypatch: pytest.MonkeyPatch) -> None:
    truth = {
        "1.5.6": False,
        "0.0.0-forced-python-fallback": False,
        "not-a-release": False,
        "2.0.0-dev4121": True,
        "2.0.1": True,
        "3.1.4": True,
    }
    for version, expected in truth.items():
        monkeypatch.setattr(duckdb, "__version__", version)
        assert supports_native_appender() is expected, version


@requires_appender
def test_the_appender_is_what_duckdb_2_exposes() -> None:
    """The dispatch keys on the version; this pins that the version implies the client surface."""
    connection = duckdb.connect()
    try:
        assert callable(connection.appender)
    finally:
        connection.close()


@both_paths
def test_writes_what_executemany_writes_all_columns(con: Any, write: Any) -> None:
    con.execute(DDL.format(name="expected"))
    con.execute(DDL.format(name="actual"))
    con.executemany("INSERT INTO expected VALUES (?, ?, ?, ?, ?, ?)", ROWS)

    assert write(con, "actual", ROWS) == len(ROWS)

    assert digest(con, "actual") == digest(con, "expected")
    con.execute("DROP TABLE expected")
    con.execute("DROP TABLE actual")


@both_paths
def test_writes_what_executemany_writes_named_columns_with_defaults(con: Any, write: Any) -> None:
    """Omitted columns take their DEFAULT (here a sequence), on both paths."""
    for name in ("expected", "actual"):
        con.execute(f"CREATE SEQUENCE {name}_seq START 7")
        con.execute(
            f"CREATE TABLE {name} (row_id BIGINT DEFAULT nextval('{name}_seq'), "
            "flag BOOLEAN, note VARCHAR, added DATE DEFAULT DATE '2024-01-01')"
        )
    con.execute("INSERT INTO expected (flag, added) VALUES (true, DATE '2020-05-05')")
    con.executemany(
        "INSERT INTO expected (note, flag) VALUES (?, ?)",
        [("a", None), (None, True), ("c", False)],
    )

    con.execute("INSERT INTO actual (flag, added) VALUES (true, DATE '2020-05-05')")
    assert (
        write(con, "actual", [("a", None), (None, True), ("c", False)], columns=["note", "flag"])
        == 3
    )

    assert digest(con, "actual") == digest(con, "expected")
    con.execute("DROP TABLE expected")
    con.execute("DROP TABLE actual")
    con.execute("DROP SEQUENCE expected_seq")
    con.execute("DROP SEQUENCE actual_seq")


@both_paths
def test_reserved_words_and_a_quoted_table_name(con: Any, write: Any) -> None:
    con.execute('CREATE TABLE "my table" ("select" VARCHAR, "from" INTEGER, "a""b" VARCHAR)')
    con.execute("CREATE TABLE plain (x VARCHAR, y INTEGER, z VARCHAR)")

    rows = [("s", 1, "q"), ("t", 2, "r"), ("u", 3, "p")]
    assert write(con, "my table", rows, columns=["select", "from", 'a"b']) == 3
    assert write(con, "plain", rows, columns=["x", "y", "z"]) == 3

    assert (
        con.execute('SELECT * FROM "my table" ORDER BY 2').fetchall()
        == con.execute("SELECT * FROM plain ORDER BY 2").fetchall()
    )
    assert con.execute("SELECT * FROM plain ORDER BY y").fetchall() == rows


@both_paths
def test_columns_may_be_any_sequence_not_only_a_list(con: Any, write: Any) -> None:
    """The dedup audit names its columns with a tuple; the appender accepts only
    a list, so the helper converts. (A review fix once passed the tuple through
    and only the public-path benchmark caught it.)"""
    con.execute("CREATE TABLE t (a INTEGER, b VARCHAR)")
    assert write(con, "t", [(1, "a"), (2, "b"), (3, "c")], columns=("a", "b")) == 3
    assert write(con, "t", iter([("d", 4)]), columns=("b", "a")) == 1
    assert con.execute("SELECT * FROM t ORDER BY a").fetchall() == [
        (1, "a"),
        (2, "b"),
        (3, "c"),
        (4, "d"),
    ]


@both_paths
def test_empty_rows_write_nothing(con: Any, write: Any) -> None:
    class Untouched:
        def __getattr__(self, name: str) -> Any:
            raise AssertionError(f"an empty write touched the connection: {name}")

    assert write(Untouched(), "t", []) == 0
    assert write(Untouched(), "t", (), columns=["a"]) == 0


@both_paths
def test_accepts_any_iterable_of_rows(con: Any, write: Any) -> None:
    con.execute("CREATE TABLE t (a INTEGER, b VARCHAR)")
    assert write(con, "t", ((n, str(n)) for n in range(5))) == 5
    assert con.execute("SELECT count(*), sum(a) FROM t").fetchone() == (5, 10)


@pytest.mark.parametrize(
    "native",
    [
        pytest.param(True, marks=requires_appender, id="appender"),
        pytest.param(False, id="prepared-statement"),
    ],
    indirect=True,
)
def test_a_failing_row_raises_and_leaves_what_its_documented_to_leave(
    con: Any, native: bool, write: Any
) -> None:
    """A bad row raises the same exception type as ``executemany``. What the
    table holds afterwards is the one difference between the paths, so each is
    pinned: the appender writes nothing, the prepared statement keeps the rows
    before the failing one (DuckDB 1.x behaviour, unchanged)."""
    con.execute("CREATE TABLE reference (id INTEGER PRIMARY KEY)")
    con.execute("CREATE TABLE actual (id INTEGER PRIMARY KEY)")
    rows = [(1,), (2,), (2,)]

    with pytest.raises(duckdb.ConstraintException) as reference:
        con.executemany("INSERT INTO reference VALUES (?)", rows)
    with pytest.raises(duckdb.ConstraintException) as failure:
        write(con, "actual", rows)

    assert type(failure.value).__name__ == type(reference.value).__name__
    assert con.execute("SELECT id FROM reference ORDER BY id").fetchall() == [(1,), (2,)]
    expected = [] if native else [(1,), (2,)]
    assert con.execute("SELECT id FROM actual ORDER BY id").fetchall() == expected


@requires_appender
def test_a_failed_appender_write_leaves_nothing_even_for_a_large_batch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One call is converted whole before anything is inserted: 100k good rows
    followed by one bad row leave the table empty."""
    monkeypatch.setattr(bulk_insert, "supports_native_appender", lambda: True)
    con = duckdb.connect()
    try:
        con.execute("CREATE TABLE t (id BIGINT)")
        with pytest.raises(duckdb.ConversionException):
            insert_rows(con, "t", [(n,) for n in range(100_000)] + [("not-a-number",)])
        assert con.execute("SELECT count(*) FROM t").fetchone() == (0,)
    finally:
        con.close()


@both_paths
def test_runs_in_the_callers_transaction(con: Any, write: Any) -> None:
    con.execute("CREATE TABLE t (a INTEGER)")
    con.execute("BEGIN")
    assert write(con, "t", [(1,), (2,), (3,)]) == 3
    assert con.execute("SELECT count(*) FROM t").fetchone() == (3,)
    con.execute("ROLLBACK")
    assert con.execute("SELECT count(*) FROM t").fetchone() == (0,)


@both_paths
def test_an_unread_select_result_on_the_connection_does_not_block_the_write(
    con: Any, write: Any
) -> None:
    """``executemany`` tolerated a SELECT the caller never fetched; so must this."""
    con.execute("CREATE TABLE t (a INTEGER)")
    con.execute("SELECT range FROM range(1000000) WHERE range < ?", [3])  # left open
    assert write(con, "t", [(1,), (2,), (3,)]) == 3
    assert con.execute("SELECT count(*) FROM t").fetchone() == (3,)


@requires_appender
def test_a_small_batch_stays_on_the_prepared_statement_on_duckdb_2(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """One or two rows are faster through a prepared statement even where the
    appender exists, and skip the drain that only the appender needs."""
    drains: list[int] = []
    monkeypatch.setattr(bulk_insert, "supports_native_appender", lambda: True)
    monkeypatch.setattr(bulk_insert, "_finish_open_result", lambda con: drains.append(1))

    recorded = RecordingConnection()
    assert insert_rows(recorded, "t", [(1, "a")], columns=["x", "y"]) == 1
    assert insert_rows(recorded, "t", [(1, "a"), (2, "b")]) == 2
    assert [sql for sql, _ in recorded.calls] == [
        'INSERT INTO "t" ("x", "y") VALUES (?, ?)',
        'INSERT INTO "t" VALUES (?, ?)',
    ]
    assert drains == []

    real = duckdb.connect()
    try:
        real.execute("CREATE TABLE t (x INTEGER, y VARCHAR)")
        rows = [(1, "a"), (2, "b"), (3, "c")]
        assert insert_rows(real, "t", rows, columns=["x", "y"]) == 3
        assert drains == [1]
        assert real.execute("SELECT * FROM t ORDER BY x").fetchall() == rows
    finally:
        real.close()


class RecordingConnection:
    """Stands in for a connection without the appender; records what it is given."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, list[Any]]] = []

    def executemany(self, sql: str, rows: list[Any]) -> None:
        self.calls.append((sql, list(rows)))


def test_the_1x_statement_is_the_one_the_sites_used_to_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No behavioural change on 1.x: the SQL is the plain INSERT each site wrote by hand."""
    monkeypatch.setattr(bulk_insert, "supports_native_appender", lambda: False)
    connection = RecordingConnection()
    assert insert_rows(connection, "t", [(1, "a"), (2, "b")], columns=["x", "y"]) == 2
    assert insert_rows(connection, "u", [(1, "a"), (2, "b")]) == 2
    assert insert_rows(connection, "u", [(1, None), (2, "b")]) == 2
    assert connection.calls == [
        ('INSERT INTO "t" ("x", "y") VALUES (?, ?)', [(1, "a"), (2, "b")]),
        ('INSERT INTO "u" VALUES (?, ?)', [(1, "a"), (2, "b")]),
        ('INSERT INTO "u" VALUES (?, ?)', [(1, None), (2, "b")]),
    ]
    # A table or column name is data, never SQL: a quote or a space cannot
    # end the identifier.
    insert_rows(connection, 'ev"il; DROP TABLE u; --', [(1,)], columns=['a"b'])
    assert connection.calls[-1][0] == ('INSERT INTO "ev""il; DROP TABLE u; --" ("a""b") VALUES (?)')


# --- every bulk row write and every version read goes through the two helpers ------


def _source_files() -> list[Path]:
    root = Path(bulk_insert.__file__).resolve().parent
    return sorted(
        path
        for path in root.rglob("*.py")
        if not any(part in {"tests", "generated"} for part in path.relative_to(root).parts)
        and not path.name.startswith("test_")
    )


def test_every_executemany_outside_tests_is_known() -> None:
    """Every ``executemany`` outside tests, by file and line, with how many times
    it occurs. A plain bulk INSERT goes through ``insert_rows``; the ones
    listed here are the dispatch itself, a statement with conflict semantics
    the appender does not have, or a fallback that only runs without pyarrow.
    A new one fails here with its line shown."""
    expected: dict[tuple[str, str], int] = {
        # the dispatch
        ("fhir4ds/bulk_insert.py", "con.executemany("): 1,
        # pyarrow-less fallbacks (pyarrow is a hard dependency): the DELETE
        # half of the dedup, and two INSERTs
        ("fhir4ds/cql/loader/fhir_loader.py", "self.con.executemany("): 3,
        ("fhir4ds/cql/terminology/closure.py", "con.executemany("): 1,  # INSERT OR IGNORE
        ("fhir4ds/claims/cli.py", "con.executemany("): 1,  # ON CONFLICT DO UPDATE
        ("fhir4ds/dedup/linkage.py", "conn.executemany(_LINKAGE_WRITE, rows)"): 1,  # OR REPLACE
    }
    repo_root = Path(bulk_insert.__file__).parent.parent
    found: dict[tuple[str, str], int] = {}
    where: dict[tuple[str, str], int] = {}
    for path in _source_files():
        name = path.relative_to(repo_root).as_posix()
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if "executemany(" in line:
                key = (name, line.strip())
                found[key] = found.get(key, 0) + 1
                where.setdefault(key, number)
    new_lines = sorted(
        f"{file}:{where[(file, text)]}  {text}"
        for file, text in found
        if found[(file, text)] != expected.get((file, text))
    )
    assert new_lines == [], "use fhir4ds.bulk_insert.insert_rows for plain bulk INSERTs"
    gone = sorted(found_key for found_key in expected if found_key not in found)
    assert gone == [], "a known executemany no longer exists; prune it"


#: Every non-test line allowed to touch DuckDB's version string, verbatim. A line not
#: listed here fails ``test_the_version_string_is_touched_only_by_known_lines``.
ALLOWED_VERSION_LINES = {
    # the one place the string is read; every other line asks this module
    'return duckdb.__version__ or ""',
    # the two engine loaders hand the text to native_slots (unchanged since before the guard)
    'suffix = native_slots.suffix_for(duckdb.__version__ or "")',
    "_duckdb_version = duckdb.__version__",
    # the devserver shows the text to a user
    "return str(duckdb.__version__)",
    # the one WRITE (FHIR4-184): the profiler's fallback engine spoofs the version so register()
    # loads no native bundle. No helper can own a write, because register() reads the attribute
    # itself; the read beside it is what is restored in the finally.
    "saved = duckdb.__version__",
    "duckdb.__version__ = native_slots.FORCED_PYTHON_FALLBACK_VERSION",
    "duckdb.__version__ = saved",
}
_VERSION_LINE = re.compile(r"\b\w*duckdb\w*\.__version__")


def version_line_violations(
    files: list[tuple[Path, str]], allowed: set[str] = ALLOWED_VERSION_LINES
) -> tuple[list[str], list[str]]:
    """(lines that touch the version string but are not allowed, allowed lines that exist nowhere)."""
    seen: set[str] = set()
    for _, code in files:
        for line in code.splitlines():
            if not line.lstrip().startswith("#") and _VERSION_LINE.search(line):
                seen.add(line.strip())
    unexpected = sorted(line for line in seen if line not in allowed)
    gone = sorted(line for line in allowed if line not in seen)
    return unexpected, gone


def test_the_version_string_is_touched_only_by_known_lines() -> None:
    """Every non-test line that reads DuckDB's version string, verbatim.

    ``duckdb_version`` parses it and hands the text on (``running_version``,
    ``version_text``). The two engine loaders hand the string to
    ``native_slots``, the devserver shows it to a user, and the profiler's
    fallback engine writes it once. A new line that touches it fails here with
    that line shown, so a comparison such as ``startswith("2.")`` cannot be
    added back beside them unnoticed; ask ``fhir4ds.duckdb_version`` instead.
    """
    files = [
        (path, path.read_text(encoding="utf-8"))
        for path in _source_files()
    ]
    unexpected, gone = version_line_violations(files)
    assert unexpected == [], f"ask fhir4ds.duckdb_version instead; new lines: {unexpected}"
    assert gone == [], f"an allowed line no longer exists; prune it: {gone}"


def test_the_version_guard_still_catches_a_planted_reader_and_writer() -> None:
    """FHIR4-184: the guard is strict for everything not listed, on both sides."""
    clean = "x = duckdb_version.version_text()\n"
    assert version_line_violations([(Path("a.py"), clean)]) == ([], sorted(ALLOWED_VERSION_LINES))
    planted = [
        'if duckdb.__version__.startswith("2."):',
        "v = duckdb.__version__",
        "suffix = native_slots.suffix_for(duckdb.__version__)",
        "duckdb.__version__ = X",
    ]
    for line in planted:
        unexpected, _ = version_line_violations([(Path("a.py"), clean + line + "\n")])
        assert line in unexpected, line
    allowed_write = "            duckdb.__version__ = saved"
    unexpected, _ = version_line_violations([(Path("a.py"), allowed_write)])
    assert unexpected == []
    commented = "# duckdb.__version__ = x"
    assert version_line_violations([(Path("a.py"), commented)])[0] == []
