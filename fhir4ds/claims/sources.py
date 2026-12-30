"""Input source providers for claims ingestion (AMUX-314).

Infrastructure layer: the only claims modules that touch DuckDB. Each
provider resolves a contract table to a SQL relation over one source kind
(CSV, Parquet, DuckDB, Postgres). Any further tabular source plugs in by
implementing ``TableProvider`` — the FHIR layer never changes.

SQL safety: identifiers go through ``quote_identifier``, paths and
connection strings through ``quote_sql_literal`` (invariant I9). The
Postgres provider uses a dedicated attachment name and raises a typed error
on a conflicting existing attachment (design A-004).
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any, Protocol

from fhir4ds.sources.base import quote_identifier, quote_sql_literal

POSTGRES_ATTACHMENT = "fhir4ds_claims_pg"

VALID_PROVIDER_TYPES = ("csv", "parquet", "duckdb", "postgres")


class ProviderError(ValueError):
    """Typed error for a misconfigured or conflicting input provider."""


class PreflightError(ProviderError):
    """A mapped table or required source column is unavailable."""


class TableProvider(Protocol):
    """Resolves contract table names to SQL relations."""

    def relation_sql(self, table: str) -> str:
        """A SQL relation (SELECT / table function call) for the table."""
        ...

    def tables(self) -> tuple[str, ...]:
        """The contract tables this provider supplies."""
        ...


def _check_table_map(table_map: dict[str, str]) -> dict[str, str]:
    if not isinstance(table_map, dict) or not table_map:
        raise ProviderError(
            "provider needs a non-empty 'tables' object mapping contract "
            "tables to source locations"
        )
    for name, value in table_map.items():
        if not isinstance(value, str) or not value:
            raise ProviderError(
                f"table {name!r} must map to a non-empty string location"
            )
    return dict(table_map)


class FileProvider:
    """CSV (``read_csv_auto``) or Parquet (``read_parquet``) files."""

    def __init__(self, kind: str, table_map: dict[str, str]) -> None:
        if kind not in ("csv", "parquet"):
            raise ProviderError(f"FileProvider kind must be csv or parquet, got {kind!r}")
        self.kind = kind
        self.table_map = _check_table_map(table_map)
        for table, path in self.table_map.items():
            if kind == "csv" and not Path(path).is_file():
                raise ProviderError(f"CSV file for table {table!r} not found: {path}")
            if kind == "parquet" and not Path(path).is_file():
                raise ProviderError(f"Parquet file for table {table!r} not found: {path}")

    def tables(self) -> tuple[str, ...]:
        return tuple(sorted(self.table_map))

    def relation_sql(self, table: str) -> str:
        try:
            path = self.table_map[table]
        except KeyError:
            raise ProviderError(f"this provider does not supply table {table!r}") from None
        if self.kind == "csv":
            # The contract applies the intended types. CSV inference can
            # reinterpret raw identifiers and code strings, losing their spelling.
            return f"read_csv_auto({quote_sql_literal(path)}, all_varchar=true, header=true)"
        return f"read_parquet({quote_sql_literal(path)})"


class DuckDBProvider:
    """Tables or views in the current (or an attached) DuckDB database."""

    def __init__(self, table_map: dict[str, str]) -> None:
        self.table_map = _check_table_map(table_map)

    def tables(self) -> tuple[str, ...]:
        return tuple(sorted(self.table_map))

    def relation_sql(self, table: str) -> str:
        try:
            qualified = self.table_map[table]
        except KeyError:
            raise ProviderError(f"this provider does not supply table {table!r}") from None
        # One layer of double quotes may quote an identifier; a quote inside a
        # part (``a"."b``) names a different relation than the one written.
        parts = [p[1:-1] if len(p) >= 2 and p[0] == p[-1] == '"' else p for p in qualified.split(".")]
        if not 1 <= len(parts) <= 3 or not all(p.isidentifier() for p in parts):
            raise ProviderError(
                f"invalid qualified DuckDB table name {qualified!r} for {table!r}"
            )
        return ".".join(quote_identifier(p) for p in parts)


class PostgresProvider:
    """Tables in a Postgres database, attached through DuckDB's postgres
    extension — the same mechanism ``fhir4ds.sources.PostgresSource`` uses."""

    def __init__(
        self,
        connection_string: str,
        table_map: dict[str, str],
        schema: str = "public",
    ) -> None:
        if not connection_string or not isinstance(connection_string, str):
            raise ProviderError("postgres provider needs a 'connection' string")
        self.connection_string = connection_string
        self.schema = schema or "public"
        if not self.schema.isidentifier():
            raise ProviderError(f"invalid Postgres schema name {self.schema!r}")
        self.table_map = _check_table_map(table_map)
        self._attached_connection = None

    def tables(self) -> tuple[str, ...]:
        return tuple(sorted(self.table_map))

    def attach(self, con: Any) -> None:
        """ATTACH the database under the dedicated attachment name.

        Raises a typed error when a *different* attachment already exists
        under the name (``ATTACH IF NOT EXISTS`` would silently keep the
        first database — the trap documented for ``fhir4ds_pg``).
        """
        if self._attached_connection is con:
            return
        if self._attached_connection is not None:
            raise ProviderError("Postgres provider is attached to another connection; detach it first")
        existing = con.execute(
            "SELECT database_name FROM duckdb_databases() WHERE database_name = ?",
            [POSTGRES_ATTACHMENT],
        ).fetchall()
        if existing:
            raise ProviderError(
                f"attachment {POSTGRES_ATTACHMENT!r} already exists; DETACH it "
                "before running claims ingestion against another Postgres database"
            )
        try:
            con.execute(
                f"ATTACH {quote_sql_literal(self.connection_string)} AS "
                f"{quote_identifier(POSTGRES_ATTACHMENT)} (TYPE postgres, READ_ONLY)"
            )
        except Exception:
            # The injected database driver may include the entire DSN in its
            # exception. Keep credentials out of public diagnostics.
            raise ProviderError("unable to attach Postgres claims source") from None
        self._attached_connection = con

    def detach(self, con: Any) -> None:
        if self._attached_connection is not con:
            raise ProviderError("Postgres provider does not own an attachment on this connection")
        con.execute(f"DETACH {quote_identifier(POSTGRES_ATTACHMENT)}")
        self._attached_connection = None

    def relation_sql(self, table: str) -> str:
        try:
            pg_table = self.table_map[table]
        except KeyError:
            raise ProviderError(f"this provider does not supply table {table!r}") from None
        if not pg_table.isidentifier():
            raise ProviderError(
                f"invalid Postgres table name {pg_table!r} for {table!r}"
            )
        if not self.schema.isidentifier():
            raise ProviderError(f"invalid Postgres schema name {self.schema!r}")
        return ".".join(
            quote_identifier(p)
            for p in (POSTGRES_ATTACHMENT, self.schema, pg_table)
        )


def provider_from_spec(spec: dict[str, Any]) -> TableProvider:
    """Build a provider from a mapping config's ``source`` block."""
    if not isinstance(spec, dict):
        raise ProviderError("'source' must be an object")
    ptype = str(spec.get("type", "")).lower()
    tables = spec.get("tables")
    if not isinstance(tables, dict):
        raise ProviderError("'source.tables' must map contract tables to locations")
    if ptype in ("csv", "parquet"):
        return FileProvider(ptype, tables)
    if ptype == "duckdb":
        return DuckDBProvider(tables)
    if ptype == "postgres":
        return PostgresProvider(
            str(spec.get("connection", "")), tables, str(spec.get("schema", "public"))
        )
    raise ProviderError(
        f"unknown source type {ptype!r}; valid types: {VALID_PROVIDER_TYPES}"
    )


def _source_rows(cursor: Any, columns: list[str], table: str) -> Iterator[dict[str, Any]]:
    """Iterate the injected query cursor without retaining raw row copies."""
    while True:
        try:
            batch = cursor.fetchmany(8192)
        except Exception as exc:
            # The cursor comes from the injected connection: no DSN is in play.
            raise PreflightError(
                f"unable to read source for mapped table {table!r}: "
                f"{type(exc).__name__}: {str(exc).splitlines()[0]}"
            ) from exc
        if not batch:
            return
        for row in batch:
            yield dict(zip(columns, row, strict=True))


def fetch_tables(
    con: Any,
    provider: TableProvider,
    mapping: Any,
) -> dict[str, list[dict[str, Any]]]:
    """Fetch + normalize every mapped table the provider supplies.

    Returns contract-shaped rows (bindings applied). This is the only place
    claims ingestion reads source data.
    """
    from .contract import CONTRACT_VERSION
    from .mapping import normalize_rows

    if mapping.contract_version != CONTRACT_VERSION:
        raise PreflightError(f"unsupported claims contract version {mapping.contract_version!r}")
    if isinstance(provider, PostgresProvider):
        provider.attach(con)
    rows_by_table: dict[str, list[dict[str, Any]]] = {}
    missing_tables = set(mapping.tables) - set(provider.tables())
    if missing_tables:
        raise PreflightError(f"provider does not supply mapped tables {sorted(missing_tables)}")
    for table in sorted(mapping.tables):
        relation = provider.relation_sql(table)
        try:
            cursor = con.execute(f"SELECT * FROM {relation}")
        except Exception as exc:
            # Translate errors from the injected connection at the boundary. A
            # local relation read names a file or a table, so the engine's reason
            # is kept; a Postgres scan error may quote the attached connection, so
            # for that provider it stays redacted.
            if isinstance(provider, PostgresProvider):
                raise PreflightError(
                    f"unable to read source for mapped table {table!r}"
                ) from None
            raise PreflightError(
                f"unable to read source for mapped table {table!r}: "
                f"{type(exc).__name__}: {str(exc).splitlines()[0]}"
            ) from exc
        columns = [d[0] for d in cursor.description]
        for fname, binding in mapping.tables[table].items():
            if binding.column is not None and binding.column not in columns:
                raise PreflightError(
                    f"table {table!r}: bound column {binding.column!r} "
                    f"(field {fname!r}) does not exist; available: {sorted(columns)}"
                )
        rows_by_table[table] = normalize_rows(table, _source_rows(cursor, columns, table), mapping)
    return rows_by_table


__all__ = [
    "DuckDBProvider",
    "FileProvider",
    "POSTGRES_ATTACHMENT",
    "PostgresProvider",
    "PreflightError",
    "ProviderError",
    "TableProvider",
    "VALID_PROVIDER_TYPES",
    "fetch_tables",
    "provider_from_spec",
]
