"""dbt-duckdb connection plugin: register the fhir4ds engine and stage the source data.

Named from a dbt-duckdb profile::

    plugins:
      - module: fhir4ds.dbt.plugin
        config:
          source_ndjson: 'data/*.ndjson'   # staged into <source_table> on connect
          source_table: resources          # default
          engine: fhirpath                 # or 'cql' to register the CQL engine too

This is the only module in fhir4ds that imports dbt; it needs ``dbt-duckdb``
(``pip install 'fhir4ds-v2[dbt]'``).
"""

from __future__ import annotations

import glob
from typing import Any

try:
    from dbt.adapters.duckdb.plugins import BasePlugin
except ImportError as exc:  # pragma: no cover - depends on the environment
    raise ImportError("fhir4ds.dbt.plugin needs dbt-duckdb: pip install 'fhir4ds-v2[dbt]'") from exc

ENGINES = ("fhirpath", "cql")


def _identifier(value: str, what: str) -> str:
    import re

    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", value):
        raise ValueError(f"{what} must be a plain SQL identifier, got {value!r}")
    return value


class Plugin(BasePlugin):
    """Configures the DuckDB connection dbt-duckdb opens (once per connection)."""

    def initialize(self, plugin_config: dict[str, Any]) -> None:
        self.config = dict(plugin_config)

    def configure_connection(self, conn) -> None:
        import fhir4ds
        from fhir4ds.cql.loader.fhir_loader import FHIRDataLoader

        engine = self.config.get("engine", "fhirpath")
        if engine not in ENGINES:
            raise ValueError(f"fhir4ds.dbt.plugin engine must be one of {ENGINES}, got {engine!r}")
        if engine == "cql":
            fhir4ds.register(conn)
        else:
            fhir4ds.register_fhirpath(conn)

        source = self.config.get("source_ndjson")
        if source:
            table = _identifier(self.config.get("source_table", "resources"), "source_table")
            paths = sorted(glob.glob(source))
            if not paths:
                raise FileNotFoundError(f"source_ndjson {source!r} matches no file")
            # Reload from scratch so each run starts from exactly the files on disk.
            conn.execute(f"DROP TABLE IF EXISTS {table}")
            loader = FHIRDataLoader(conn, table_name=table)
            for path in paths:
                loader.load_ndjson(path)
