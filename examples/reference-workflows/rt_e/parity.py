"""Pure parity logic (RT-E): column names, types, row counts and normalized row digests.

Nothing here touches DuckDB or a file. A relation is described by a *fingerprint*:

    {"columns": [[name, type], ...], "rows": <count>, "digest": <sha256>, "sample": [...]}

The digest keeps row MULTIPLICITY (duplicates stay) and NULLs (a sentinel distinct from every
string), so a lost duplicate or a null that became an empty string is a mismatch.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

NULL = "\x00null\x00"


def normalize_cell(value) -> str:
    """One cell as text: null -> sentinel; numbers in a canonical spelling; others via JSON."""
    if value is None:
        return NULL
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(float(value)) if isinstance(value, float) else str(value)
    if isinstance(value, (dict, list)):
        return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    if isinstance(value, (bytes, bytearray)):
        return value.hex()
    return str(value)


def digest_rows(rows: list[list]) -> str:
    """sha256 over the sorted normalized rows: order-independent, multiplicity-preserving."""
    # one JSON array per row: a cell cannot be confused with a row boundary, whatever it contains
    lines = sorted(json.dumps([normalize_cell(cell) for cell in row], ensure_ascii=False) for row in rows)
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


def fingerprint(columns: list[tuple[str, str]], rows: list[list]) -> dict:
    return {"columns": [list(c) for c in columns], "rows": len(rows), "digest": digest_rows(rows)}


def compare(left: dict, right: dict, *, left_name: str, right_name: str) -> dict:
    """Compare two fingerprints. Every difference is named; equal means equal on all four axes."""
    problems = []
    if [c[0] for c in left["columns"]] != [c[0] for c in right["columns"]]:
        problems.append({"kind": "column-names", "left": [c[0] for c in left["columns"]],
                         "right": [c[0] for c in right["columns"]]})
    elif [c[1] for c in left["columns"]] != [c[1] for c in right["columns"]]:
        problems.append({"kind": "column-types",
                         "left": {c[0]: c[1] for c in left["columns"] if dict(right["columns"]).get(c[0]) != c[1]},
                         "right": {c[0]: c[1] for c in right["columns"] if dict(left["columns"]).get(c[0]) != c[1]}})
    if left["rows"] != right["rows"]:
        problems.append({"kind": "row-count", "left": left["rows"], "right": right["rows"]})
    if left.get("digest") != right.get("digest"):
        problems.append({"kind": "rows", "left_digest": left.get("digest"), "right_digest": right.get("digest")})
    return {"relation": left_name, "left": left_name, "right": right_name, "equal": not problems, "problems": problems,
            "rows": left["rows"]}


def parity_table(direct: dict[str, dict], dbt: dict[str, dict]) -> dict:
    """Compare two routes' relations by name.

    Names on both sides are compared; a name present on one side only is reported under
    ``only_left`` / ``only_right`` and counts as NOT equal for the side that should have had it
    (the caller says which side is the reference through ``reference``).
    """
    shared = sorted(set(direct) & set(dbt))
    rows = [compare(direct[n], dbt[n], left_name=f"direct:{n}", right_name=f"dbt:{n}") for n in shared]
    return {"relations": rows, "only_direct": sorted(set(direct) - set(dbt)), "only_dbt": sorted(set(dbt) - set(direct)),
            "all_equal": all(r["equal"] for r in rows) and not (set(direct) - set(dbt))}


def normalize_sql(text: str) -> str:
    """Whitespace-normalized SQL: line-trimmed, blank lines dropped, runs of spaces collapsed."""
    lines = [" ".join(line.split()) for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


def unwrap_model_file(text: str) -> str:
    """The model SQL inside a generated model file.

    The generator writes two Jinja header lines (the engine guard and the ``depends_on`` hint)
    and wraps the SQL in ``{% raw %}`` ... ``{% endraw %}``. A file without that wrapper is
    returned unchanged so a hand-written model can still be compared.
    """
    lines = text.splitlines()
    if "{% raw %}" in lines and "{% endraw %}" in lines:
        return "\n".join(lines[lines.index("{% raw %}") + 1: lines.index("{% endraw %}")])
    return text


def model_identity(model_sql: str, file_text: str) -> dict:
    """Equal after unwrapping and whitespace normalization, with the first differing line when not."""
    a, b = normalize_sql(model_sql).splitlines(), normalize_sql(unwrap_model_file(file_text)).splitlines()
    first = next((i for i, (x, y) in enumerate(zip(a, b, strict=False)) if x != y), None)
    equal = first is None and len(a) == len(b)
    return {"equal": equal, "first_differing_line": first,
            "left_line": a[first][:200] if first is not None else None,
            "right_line": b[first][:200] if first is not None else None}


IGNORED_IN_PROJECT = ("data", "target", "logs", "dbt_packages", "__pycache__")  # staged input and dbt output


def tree_digest(root, *, generated_only: bool = False) -> dict:
    """``{relative path: sha256}`` over files under ``root``.

    ``generated_only`` skips the staged input (``data/``) and dbt's output directories, so two
    ``dbt init`` runs from one manifest can be compared for reproducibility.
    """
    root = Path(root)
    files = [path for path in sorted(root.rglob("*")) if path.is_file()
             and not (generated_only and path.relative_to(root).parts[0] in IGNORED_IN_PROJECT)]
    return {str(path.relative_to(root)): sha256_file_(path) for path in files}


def sha256_file_(path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()
