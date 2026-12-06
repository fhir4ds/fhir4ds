"""
Shared utilities for sql-on-fhir-py.
"""


import re


_SAFE_IDENTIFIER_RE = re.compile(r"^[a-zA-Z_][a-zA-Z0-9_]*$")


def quote_identifier(name: str) -> str:
    """Quote a SQL identifier, rejecting names that could enable injection.

    Public helper used by both ``viewdef`` (column/table references in
    generated SQL) and ``sqlquery`` (relatedArtifact labels and parameter
    names materialized as DuckDB views). The validation regex requires
    identifiers to start with a letter or underscore and contain only
    alphanumeric characters and underscores; valid identifiers are then
    double-quoted per DuckDB SQL identifier syntax.

    Raises:
        ValueError: when ``name`` is not a string, empty, or contains
            characters outside the safe-identifier regex.
    """
    if not isinstance(name, str) or not name or not _SAFE_IDENTIFIER_RE.match(name):
        raise ValueError(
            f"Invalid SQL identifier: {name!r}. "
            "SQL identifiers must start with a letter or underscore and contain "
            "only alphanumeric characters and underscores."
        )
    return f'"{name}"'


def quote_sql_identifier(name: str) -> str:
    """Escape-and-quote a PHYSICAL DuckDB identifier (schema/table/column).

    Unlike the strict :func:`quote_identifier` (logical-model names that
    must satisfy the safe-identifier allowlist), physical DDL identifiers
    such as runner schemas, view names, and introspected result columns may
    legitimately be mixed-case, contain spaces, or collide with SQL reserved
    words. This quoter accepts any non-empty string identifier and makes it
    safe by doubling embedded double quotes — the same doctrine as
    ``fhir4ds.sources.base.quote_identifier`` (AMUX-152 #27).
    """
    if not isinstance(name, str) or not name:
        raise ValueError(
            f"Invalid SQL identifier: {name!r} (non-empty string required)"
        )
    return '"' + name.replace('"', '""') + '"'


def fold_sql_identifier(name: str) -> str:
    """The key a SQL identifier denotes once the engine has folded it.

    DuckDB resolves identifiers CASE-INSENSITIVELY (unlike PostgreSQL), so
    ``"Pats"`` and ``"pats"`` are one relation and ``$p``/``$P`` are one
    named-parameter token. Anything that keys a map by an identifier the engine
    will resolve — a materialised relation name, a named parameter, a
    ``joins[].view`` target — must fold through this function, or two spellings
    of one name become two entries and the engine silently binds one to the
    other.

    Both callers rely on the same fact: SQL-on-FHIR names satisfy the ``sql-name``
    invariant (``^[A-Za-z][A-Za-z0-9_]*$``), which admits only ASCII, and
    DuckDB's fold is ASCII lower-casing — so ``str.lower()`` here IS the
    engine's fold, not an approximation of it. The TypeScript counterpart is
    ``sqlNameKey`` in ``web/shared/compose``.
    """
    return name.lower()


def pluralize_resource(resource: str) -> str:
    """Convert a FHIR resource type to its pluralized table name.

    Applies English pluralization rules suitable for FHIR resource types:
    - Special plurals (e.g., Person -> people)
    - Consonant + y -> ies (e.g., Library -> libraries)
    - Sibilants (s, x, ch, sh) -> es (e.g., DiagnosticFocus -> diagnosticfocuses)
    - Default: append s (e.g., Patient -> patients)

    Args:
        resource: FHIR resource type (e.g., "Patient", "Observation")

    Returns:
        Lowercase pluralized table name (e.g., "patients", "observations")
    """
    resource_lower = resource.lower()

    # Handle special plurals
    special_plurals = {
        "person": "people",
    }

    if resource_lower in special_plurals:
        return special_plurals[resource_lower]

    # Standard pluralization rules
    if resource_lower.endswith("y") and len(resource_lower) > 1 and resource_lower[-2] not in "aeiou":
        # Words ending in consonant + y: change y to ies
        return resource_lower[:-1] + "ies"
    elif resource_lower.endswith(("s", "x", "ch", "sh")):
        return resource_lower + "es"
    else:
        return resource_lower + "s"
