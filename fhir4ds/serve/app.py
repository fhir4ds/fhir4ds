"""FastAPI application factory for the FHIR R4 / SQL-on-FHIR surface.

Shape of the app:

* every route handler is a plain ``def`` — DuckDB is synchronous, so an
  ``async def`` handler would block the event loop;
* one shared DuckDB connection guarded by a
  :class:`threading.Lock` (:class:`~fhir4ds.serve.config.ServeContext`);
* FHIR resources are plain dicts (no pydantic FHIR models);
* every error is a FHIR ``OperationOutcome``.
"""

from __future__ import annotations

import json
import logging
from contextlib import asynccontextmanager
from typing import Any

try:
    from fastapi import FastAPI, Request
    from fastapi.exceptions import RequestValidationError
    from fastapi.responses import JSONResponse
    from starlette.exceptions import HTTPException
except ImportError as exc:  # actionable: name the missing extra, not the module
    raise RuntimeError(
        "fhir4ds.serve requires the optional serve extra: "
        "pip install 'fhir4ds-v2[serve]'"
    ) from exc

from .config import ServeConfig, ServeContext
from .errors import Issue, ServeError
from .metadata import build_capability_statement
from .routes import ROUTERS
from .routes import cql as cql_routes
from .store import REGISTRY_TABLE, ResourceStore

logger = logging.getLogger(__name__)

FHIR_JSON = "application/fhir+json"

_DESCRIPTION = (
    "FHIR R4 HTTP surface for the fhir4ds engine. Serves SQL-on-FHIR v2 "
    "`$sqlquery-run` (Analytics Layer) and `$viewdefinition-run` / `$run` "
    "(view evaluation), with the Library and ViewDefinition registries that "
    "back them. Read/execute only: no writes beyond the definition registry."
)


class _TrackedResourceStore(ResourceStore):
    """ResourceStore subclass that marks definition writes dirty for publish_state()."""

    def __init__(self, connection: Any) -> None:
        super().__init__(connection)
        self.dirty = False

    def put(self, resource: Any) -> dict:
        stored = super().put(resource)
        self.dirty = True
        return stored


def create_app(
    config: ServeConfig | None = None,
    *,
    connection: Any = None,
) -> FastAPI:
    """Build the ASGI application.

    Args:
        config: Service configuration; defaults to :class:`ServeConfig`.
        connection: Pre-built DuckDB connection. When omitted, one is created
            from ``config`` via :func:`fhir4ds.connection.create_connection`
            (which registers the fhirpath/CQL UDFs the generated SQL needs).

    Returns:
        A configured :class:`fastapi.FastAPI` instance.
    """
    from fhir4ds import __version__ as engine_version

    if config is not None and not isinstance(config, ServeConfig):
        # QA-D8H-003 (INV-8): a str/dict config leaked a raw
        # AttributeError ('str' object has no attribute 'database') far
        # from the call site.
        raise TypeError(
            "config must be a ServeConfig or None, got "
            f"{type(config).__name__}"
        )
    settings = config or ServeConfig()
    if connection is not None:
        # QA-D13S-001 (INV-8, QA-D8H-003/QA-D11E-001 sibling): a str/int
        # connection leaked a raw AttributeError ('execute') deep inside
        # ensure_schema; a closed one leaked a bare ConnectionException.
        import duckdb as _duckdb_mod

        if not isinstance(connection, _duckdb_mod.DuckDBPyConnection):
            raise TypeError(
                "connection must be a DuckDB connection "
                f"(see fhir4ds.connection.create_connection), got "
                f"{type(connection).__name__}"
            )
        try:
            connection.execute("SELECT 1").fetchone()
        except _duckdb_mod.ConnectionException:
            raise _duckdb_mod.ConnectionException(
                "Cannot start fhir4ds serve: DuckDB connection is closed"
            ) from None
    if connection is None:
        connection = _connect(settings)

    context = ServeContext(config=settings, connection=connection)
    context.store = _TrackedResourceStore(connection)
    with context.lock:
        context.store.ensure_schema()

    # API-key tiers (see auth.py). Fail-closed: a tier without a key answers
    # 401 for everyone, and the boot log states which tiers are active.
    from .auth import KeyRegistry

    context.keys = KeyRegistry(
        admin_key=settings.admin_key,
        write_key=settings.write_key,
        key_store=settings.key_store,
    )

    # Phase 3: the versioned log, the publish store, and the flush loop. Built
    # before the app so the lifespan can shut the flush thread down.
    writes_router = _configure_writes(context, settings) if settings.writes_enabled else None

    # REV-002 / QA-D13-007: warm shipped IPS ValueSets at startup when writes are enabled
    # (so anonymous POST /Patient/{id}/$summary does not mutate valueset_codes on first hit,
    # and without creating an empty `resources` table when writes_enabled=False).
    if settings.writes_enabled and settings.register_udfs:
        from fhir4ds.viewdef.ips_summary import load_ips_valuesets

        with context.lock:
            try:
                load_ips_valuesets(connection)
            except Exception as exc:  # noqa: BLE001 - read-only/custom DBs stay up
                logger.debug("IPS valueset warmup at startup skipped: %s", exc)

    app = FastAPI(
        title=settings.title,
        version=engine_version,
        description=_DESCRIPTION,
        lifespan=_lifespan(context),
    )
    app.state.serve = context

    # The guard wraps everything: body cap + tier enforcement before routing.
    from .guard import GuardMiddleware

    app.add_middleware(
        GuardMiddleware,
        registry=context.keys,
        max_request_bytes=settings.max_request_bytes,
    )

    # Optional CORS: lets a trusted site (e.g. the docs page) run live
    # examples against this API from the browser. Key headers are allowed so
    # a keyed write can also run in-page; credentials mode stays off.
    if settings.cors_origins:
        from starlette.middleware.cors import CORSMiddleware

        app.add_middleware(
            CORSMiddleware,
            allow_origins=list(settings.cors_origins),
            allow_methods=["GET", "HEAD", "POST", "PUT", "DELETE", "OPTIONS"],
            allow_headers=[
                "Content-Type",
                "Accept",
                "If-Match",
                "Authorization",
                "X-Admin-Key",
                "X-Write-Key",
            ],
            max_age=600,
        )

    for router in ROUTERS:
        app.include_router(router)

    # The CQL conformance facade is mounted together with its CapabilityStatement
    # declaration, so /metadata advertises `$cql` exactly when the route exists.
    if settings.cql_facade:
        cql_routes.mount(app, settings)

    # Generic resource routes come last: FastAPI matches in registration order,
    # so /Library and /ViewDefinition (and their operations) keep winning.
    if writes_router is not None:
        app.include_router(writes_router)

    # Derived, never hand-written: walks the registered routes.
    context.capability_statement = build_capability_statement(app, title=settings.title)

    _install_error_handlers(app)
    return app


def _configure_writes(context: ServeContext, settings: ServeConfig) -> Any:
    """Create the log, the writer and the flush loop; return the writes router."""
    from . import versioning
    from .flusher import FlushManager
    from .writes import ResourceWriter
    from .writes import router as writes_router

    with context.lock:
        versioning.ensure_schema(context.connection)
        database_seq = versioning.next_seq(context.connection)

    try:
        publish_store = settings.publish_store()
    except ImportError as exc:  # pragma: no cover - depends on the install
        raise RuntimeError(
            "publish_backend='hf' requires the optional hf extra: "
            "pip install 'fhir4ds-v2[serve,hf]'"
        ) from exc

    # The writer continues from whichever is further ahead: the log's own rows
    # (a database that survived a restart) or the published state (a fresh
    # in-memory database against an existing dataset).
    context.writer = ResourceWriter(
        context.connection, seq=max(database_seq, publish_store.current_seq())
    )

    # Restart durability: fold the published dataset back into this process —
    # log rows keep their original _seq/tombstones, definitions return to the
    # registry. Per-file problems are logged and skipped inside; a snapshot
    # failure here means the dataset itself is unreachable, which must surface.
    try:
        from .rehydrate import rehydrate

        _, _, context.rehydrate_skipped_parts = rehydrate(
            context.connection, publish_store, context.store
        )
        # QA-D13H-003: rehydration may have restored published rows whose
        # ``_seq`` is ahead of meta/state.json (a crash between the part
        # write and the state write). The writer must continue from the
        # log's actual maximum, or the next write collides with a restored
        # version and a later boot silently drops it.
        context.writer.advance_to(versioning.next_seq(context.connection))
        _adopt_keys(context, publish_store)
        if hasattr(context.store, "dirty"):
            # Rehydrated definitions are already in the publish store.
            context.store.dirty = False
    except Exception as exc:  # noqa: BLE001 - the surface stays up, loudly
        logger.exception("dataset rehydration failed; serving from a fresh log")
        context.rehydrate_error = f"{type(exc).__name__}: {exc}"

    context.flusher = FlushManager(
        publish_store,
        interval=settings.flush_interval_seconds,
        batch_size=settings.flush_batch_size,
        definition_provider=lambda: _definitions(context),
        key_provider=(
            context.keys.key_snapshot if context.keys is not None else None
        ),
        autostart=settings.flush_autostart,
    )
    return writes_router


def _adopt_keys(context: ServeContext, publish_store: Any) -> None:
    """Load the persisted write-key snapshot from the dataset, when present."""
    import json as _json
    from pathlib import Path as _Path

    from .flusher import KEY_SNAPSHOT_PATH

    if context.keys is None:
        return
    snapshot_file = _Path(publish_store.snapshot()) / KEY_SNAPSHOT_PATH
    if not snapshot_file.is_file():
        return
    try:
        context.keys.adopt_write_keys(_json.loads(snapshot_file.read_text("utf-8")))
    except (OSError, ValueError):
        logger.warning("write-key snapshot unreadable; using env bootstrap keys")


def _definitions(context: ServeContext) -> list[dict]:
    """Served Library/ViewDefinition resources, for the dataset's definition files."""
    rows = context.run_locked(
        lambda: context.connection.execute(
            f"SELECT body FROM {REGISTRY_TABLE} ORDER BY resource_type, id"
        ).fetchall()
    )
    return [json.loads(row[0]) for row in rows]


def _lifespan(context: ServeContext) -> Any:
    """Stop the flush thread on shutdown, publishing anything still buffered."""

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> Any:
        try:
            yield
        finally:
            flusher = context.flusher
            if flusher is not None:
                flusher.stop()
                if flusher.pending():
                    try:
                        flusher.flush()
                    except Exception:  # noqa: BLE001 - shutdown must not raise
                        logger.exception("final flush failed")
                # Second code review (v0.0.30): the dirty flag is cleared only
                # after a publish that actually succeeded. flush() does not
                # raise on a publish failure - it re-buffers and returns
                # committed=0 - and the old code cleared the flag regardless,
                # so a runtime POST /ViewDefinition or /Library made before
                # shutdown was dropped with nothing logged. The condition is
                # "is anything dirty", not flush_autostart: whether a
                # definition needs publishing does not depend on whether row
                # flushing is automatic.
                if getattr(context.store, "dirty", False):
                    if flusher.last_error is None:
                        try:
                            flusher.publish_state()
                        except Exception:  # noqa: BLE001 - shutdown must not raise
                            logger.exception("final definition state publish failed")
                        else:
                            context.store.dirty = False
                    if getattr(context.store, "dirty", False):
                        # Either the row flush failed (so nothing new can be
                        # published) or the publish above failed. Say so; the
                        # definitions stay in the local registry.
                        logger.warning(
                            "shutdown: definition state was not published "
                            "(flush_error=%s); runtime definition edits stay local",
                            flusher.last_error,
                        )

    return lifespan


def _connect(settings: ServeConfig) -> Any:
    from fhir4ds.connection import create_connection

    return create_connection(settings.database, register_udfs=settings.register_udfs)


def _install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ServeError)
    def handle_serve_error(request: Request, exc: ServeError) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content=exc.outcome,
            media_type=FHIR_JSON,
        )

    @app.exception_handler(RequestValidationError)
    def handle_validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        """Convert framework-level body/query failures into OperationOutcomes."""
        detail = "; ".join(
            f"{'.'.join(str(part) for part in error.get('loc', ()))}: {error.get('msg', '')}"
            for error in exc.errors()
        )
        outcome = {
            "resourceType": "OperationOutcome",
            "issue": [
                Issue(code="structure", diagnostics=detail or "Invalid request").to_dict()
            ],
        }
        return JSONResponse(status_code=400, content=outcome, media_type=FHIR_JSON)

    @app.exception_handler(HTTPException)
    def handle_http_exception(request: Request, exc: HTTPException) -> JSONResponse:
        """QA-D13E-001: framework HTTPExceptions must be OperationOutcomes too.

        FastAPI converts body-READ failures that are not JSONDecodeError
        (invalid UTF-8, a deep-nesting RecursionError) into
        ``HTTPException(400, "There was an error parsing the body")``, which
        its default handler renders as a bare ``{"detail": ...}`` — the one
        error shape this surface must never emit. The exception's own headers
        are kept: Starlette attaches ``Allow`` to a 405 (RFC 9110 §15.4.6).
        """
        detail = exc.detail if isinstance(exc.detail, str) else "Invalid request"
        outcome = {
            "resourceType": "OperationOutcome",
            "issue": [Issue(code="structure", diagnostics=detail).to_dict()],
        }
        return JSONResponse(
            status_code=exc.status_code,
            content=outcome,
            media_type=FHIR_JSON,
            headers=dict(exc.headers) if exc.headers else None,
        )

    @app.exception_handler(Exception)
    def handle_unexpected(request: Request, exc: Exception) -> JSONResponse:
        """Last resort: never leak a traceback to a FHIR client."""
        logger.exception("Unhandled error serving %s %s", request.method, request.url.path)
        outcome = {
            "resourceType": "OperationOutcome",
            "issue": [
                Issue(
                    code="exception",
                    diagnostics=f"Internal server error: {type(exc).__name__}",
                ).to_dict()
            ],
        }
        return JSONResponse(status_code=500, content=outcome, media_type=FHIR_JSON)


__all__ = ["create_app"]
