"""Typed error hierarchy for ``fhir4ds.sqlquery``.

All errors inherit from :class:`SQLError`. Per BUGFIX-001, `SQLError`
inherits from :class:`fhir4ds.viewdef.errors.SQLOnFHIRError` so consumers
catching the existing SQL-on-FHIR root also catch SQLQuery errors.
`SQLOnFHIRError` already inherits from `ValueError`, so the broader
`except ValueError:` form still works transitively.
"""

from __future__ import annotations

from ..viewdef.errors import SQLOnFHIRError


class SQLError(SQLOnFHIRError):
    """Base class for all ``fhir4ds.sqlquery`` typed errors."""


class SQLQueryParseError(SQLError):
    """Raised when a FHIR Library JSON cannot be parsed into a SQLQuery/SQLView."""


class SQLQueryValidationError(SQLError):
    """Raised when a parsed SQLQuery/SQLView violates the profile invariants."""


class UnsupportedDialectError(SQLError):
    """Raised when no ``content[].contentType`` matches a supported DuckDB dialect.

    Supported dialects: ``application/sql`` and ``application/sql;dialect=duckdb``.
    """


class SQLQueryCycleError(SQLError):
    """Raised when ``relatedArtifact`` dependency resolution detects a cycle."""


class SQLQueryMaterializationError(SQLError):
    """Raised when a ``relatedArtifact`` ViewDefinition/SQLView cannot be resolved.

    Also the class a CREATE failure is reported with, on every engine: build it
    through :meth:`for_view` so the label and canonical are named in one format.
    """

    @classmethod
    def for_view(cls, label: str, resource: str, cause: BaseException | str) -> "SQLQueryMaterializationError":
        """A CREATE that failed for ``label`` / ``resource``, with the engine's text.

        ``cause`` is the exception the engine raised (kept as ``__cause__``) or
        its message as text, for adapters that receive the text across a seam.
        """
        error = cls(
            f"Failed to materialize relatedArtifact.label={label!r} "
            f"resource={resource!r}: {cause}"
        )
        if isinstance(cause, BaseException):
            error.__cause__ = cause
        return error


class SQLQueryRowLimitError(SQLQueryMaterializationError):
    """A materialised view produced more rows than the runner will carry.

    A ``joins[].view`` whose ON key is not unique multiplies every row of the
    consuming view by the number of target rows sharing that key, and nothing
    downstream bounds the product: a Query body joining a few such views runs
    the engine out of memory (`duckdb.OutOfMemoryException: Failed to allocate
    block`, naming no node) long before the result cap applies to it. The
    runner therefore bounds the rows a JOIN-BEARING view may produce
    (``SQLQueryRunner(max_view_rows=...)``) and refuses at the bound, naming the
    view, its join target, the rows it observed and the cap.

    It is a :class:`SQLQueryMaterializationError` so a caller that already
    catches the CREATE family keeps catching it.
    """


class SQLQueryTypeError(SQLError):
    """Raised when a parameter value cannot be coerced to its declared FHIR type."""
