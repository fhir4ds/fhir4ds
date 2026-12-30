"""dbt-duckdb connection plugin: register the fhir4ds engine and stage the source data.

Named from a dbt-duckdb profile::

    plugins:
      - module: fhir4ds.dbt.plugin
        config:
          source_ndjson: '/srv/fhir-export/*.ndjson'  # optional: stage these files
          source_table: raw.fhir                       # default resources; [schema.]table
          engine: fhirpath                             # or 'cql' for the CQL engine too

Two responsibilities, deliberately separated (PR121-R02):

- **Engine registration** happens for every connection dbt opens, whatever the
  command: the generated SQL calls ``fhirpath*`` functions.
- **Source staging** happens only for commands that build or test models
  (``run``, ``build``, ``test``, ``seed``, ``snapshot``), never for ``dbt debug``,
  ``compile`` or ``docs``. A refresh loads the whole sorted file set into a candidate
  table and publishes it in one transaction, so a malformed or missing file leaves the
  previous snapshot untouched. Without ``source_ndjson`` nothing is staged: the source
  table is managed externally.

This is the only module in fhir4ds that imports dbt; it needs ``dbt-duckdb``
(``pip install 'fhir4ds-v2[dbt]'``).
"""

from __future__ import annotations

import glob
import re
from typing import Any

try:
    from dbt.adapters.duckdb.plugins import BasePlugin
except ImportError as exc:  # pragma: no cover - depends on the environment
    raise ImportError("fhir4ds.dbt.plugin needs dbt-duckdb: pip install 'fhir4ds-v2[dbt]'") from exc

ENGINES = ("fhirpath", "cql")
REFRESH_COMMANDS = frozenset({"run", "build", "test", "seed", "snapshot"})
CANDIDATE_PREFIX = "_fhir4ds_staging_"
_IDENTIFIER = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def quoted_source(source_table: str) -> tuple[str, str, str]:
    """Validate ``[schema.]table`` and return ``(schema, table, quoted relation)``."""
    parts = source_table.split(".") if isinstance(source_table, str) else []
    if len(parts) > 2 or not all(_IDENTIFIER.fullmatch(p) for p in parts):
        raise ValueError(
            f"fhir4ds.dbt.plugin source_table must be `[schema.]table` with plain "
            f"identifier parts, got {source_table!r}"
        )
    schema = parts[0] if len(parts) == 2 else "main"
    table = parts[-1]
    return schema, table, f'"{schema}"."{table}"'


class Plugin(BasePlugin):
    """Configures the DuckDB connection dbt-duckdb opens (once per connection)."""

    def initialize(self, plugin_config: dict[str, Any]) -> None:
        self.config = dict(plugin_config)
        self.schema, self.table, self.relation = quoted_source(
            self.config.get("source_table", "resources")
        )
        engine = self.config.get("engine", "fhirpath")
        if engine not in ENGINES:
            raise ValueError(f"fhir4ds.dbt.plugin engine must be one of {ENGINES}, got {engine!r}")

    def configure_connection(self, conn) -> None:
        import fhir4ds

        if self.config.get("engine", "fhirpath") == "cql":
            fhir4ds.register(conn)
        else:
            fhir4ds.register_fhirpath(conn)
        source = self.config.get("source_ndjson")
        if source and _is_build_command():
            self.refresh_source(conn, source)

    def refresh_source(self, conn, source_ndjson: str) -> int:
        """Stage every file matched by ``source_ndjson`` into the source table.

        Returns the number of files loaded. The previous snapshot survives any
        error: all files are loaded into a candidate table first and the swap is
        one transaction.
        """
        from fhir4ds.cql.loader.fhir_loader import FHIRDataLoader

        paths = sorted(glob.glob(source_ndjson))
        if not paths:
            raise FileNotFoundError(f"source_ndjson {source_ndjson!r} matches no file")
        # The candidate table is created unqualified, so it lands in the
        # connection's CURRENT schema: the collision guard must compare with
        # that schema, not with a hardcoded ``main``.
        current_schema = str(conn.execute("SELECT current_schema()").fetchone()[0]).lower()
        if self.schema.lower() == current_schema and self.table.lower().startswith(CANDIDATE_PREFIX.lower()):
            raise ValueError(
                f"source_table {self.table!r} collides with the staging prefix {CANDIDATE_PREFIX!r}"
            )
        candidate = f"{CANDIDATE_PREFIX}{self.table}"
        conn.execute(f'DROP TABLE IF EXISTS "{candidate}"')
        loader = FHIRDataLoader(conn, table_name=candidate)
        try:
            for path in paths:
                loader.load_ndjson(path)
            conn.execute("BEGIN")
            try:
                if self.schema != "main":
                    conn.execute(f'CREATE SCHEMA IF NOT EXISTS "{self.schema}"')
                conn.execute(f"DROP TABLE IF EXISTS {self.relation}")
                conn.execute(f'CREATE TABLE {self.relation} AS SELECT * FROM "{candidate}"')
                conn.execute("COMMIT")
            except Exception:
                conn.execute("ROLLBACK")
                raise
        finally:
            conn.execute(f'DROP TABLE IF EXISTS "{candidate}"')
        return len(paths)


def _is_build_command() -> bool:
    """True when dbt is running a command that builds or tests models.

    Outside a dbt invocation (no command recorded) staging is requested.
    """
    try:
        from dbt.flags import get_flags

        which = getattr(get_flags(), "WHICH", None)
    except (ImportError, AttributeError):
        # Not inside a dbt invocation (no flags module state): stage.
        return True
    return which is None or which in REFRESH_COMMANDS
