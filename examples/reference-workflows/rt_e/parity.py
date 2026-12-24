"""Pure parity logic (RT-E): column names, types, row counts and typed row digests.

Nothing here touches DuckDB or a file. A relation is described by a *fingerprint*:

    {"format": <digest format>, "columns": [[name, type], ...], "rows": <count>, "digest": <sha256>}

The digest keeps row MULTIPLICITY (duplicates stay) and the TYPE of every cell: each cell is a
tagged structure (null is JSON null, a string is ``{"s": ...}``, a Decimal keeps its exact text),
so a lost duplicate, a null that became an empty string or a number that became text is a mismatch.
"""

from __future__ import annotations

import datetime
import hashlib
import json
import re
import uuid
from decimal import Decimal
from pathlib import Path

DIGEST_FORMAT = "typed-v2"      # compared fingerprints must carry the same format (``compare`` refuses otherwise)

# The relations the dbt project NAMES as models and the direct composition inlines into
# ``drug_exposure``. Structural (it comes from the composition manifest), so it holds for any
# cohort; pinned against the built-in demo by the tests.
DBT_ONLY_NAMED_STEPS = ("drug_exposure__immunization", "drug_exposure__medication_administration",
                        "drug_exposure__medication_dispense", "drug_exposure__medication_request",
                        "drug_exposure__medication_statement", "omop_conceptmap")


class FormatMismatch(ValueError):
    """Two fingerprints of different digest formats: their digests are not comparable."""


def _temporal(value) -> str:
    return value.isoformat() if isinstance(value, (datetime.datetime, datetime.date, datetime.time)) else str(value)


def normalize_cell(value):
    """One cell as a tagged, JSON-ready structure: every type has its own tag and spelling.

    null -> ``None``; bool ``{"b"}``; int ``{"i"}``; float ``{"f"}`` (shortest round-trip text);
    Decimal ``{"d"}`` (its exact text); str ``{"s"}``; bytes ``{"x"}`` (hex); date/time/interval
    ``{"t": [type, ISO text]}``; UUID ``{"u"}``; a list or tuple ``{"a": [...]}``; a struct or map
    ``{"o": {key text: cell}}`` - each nested value through this same function, so a nested type
    is never flattened to text. A type without a serialization is an error, never a fallback.
    """
    if value is None:
        return None
    if isinstance(value, bool):
        return {"b": value}
    if isinstance(value, int):
        return {"i": str(value)}
    if isinstance(value, float):
        return {"f": repr(value)}
    if isinstance(value, Decimal):
        return {"d": str(value)}
    if isinstance(value, str):
        return {"s": value}
    if isinstance(value, (bytes, bytearray, memoryview)):
        return {"x": bytes(value).hex()}
    if isinstance(value, (datetime.datetime, datetime.date, datetime.time, datetime.timedelta)):
        return {"t": [type(value).__name__, _temporal(value)]}
    if isinstance(value, uuid.UUID):
        return {"u": str(value)}
    if isinstance(value, dict):
        return {"o": {json.dumps(normalize_cell(key), sort_keys=True, ensure_ascii=False): normalize_cell(item)
                      for key, item in value.items()}}
    if isinstance(value, (list, tuple)):
        return {"a": [normalize_cell(item) for item in value]}
    raise TypeError(f"no typed serialization for a cell of type {type(value).__name__}: add one to normalize_cell")


def digest_rows(rows: list[list]) -> str:
    """sha256 over the sorted rows, one JSON document per row: order-independent, multiplicity-preserving."""
    lines = sorted(json.dumps([normalize_cell(cell) for cell in row], ensure_ascii=False, sort_keys=True, separators=(",", ":"))
                   for row in rows)
    text = f"{DIGEST_FORMAT}\n" + "\n".join(lines)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def fingerprint(columns: list[tuple[str, str]], rows: list[list]) -> dict:
    return {"format": DIGEST_FORMAT, "columns": [list(c) for c in columns], "rows": len(rows), "digest": digest_rows(rows)}


def compare(left: dict, right: dict, *, left_name: str, right_name: str) -> dict:
    """Compare two fingerprints. Every difference is named; equal means equal on all four axes.

    Each side's own row count is reported (``left_rows`` / ``right_rows``). Fingerprints of
    different digest formats are refused, never compared.
    """
    if not left.get("format") or left.get("format") != right.get("format"):
        raise FormatMismatch(f"fingerprints of {left_name} ({left.get('format')}) and {right_name} ({right.get('format')}) "
                             f"have different digest formats; only {DIGEST_FORMAT} fingerprints are comparable")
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
    if left["digest"] != right["digest"]:
        problems.append({"kind": "rows", "left_digest": left["digest"], "right_digest": right["digest"]})
    return {"relation": left_name, "left": left_name, "right": right_name, "equal": not problems, "problems": problems,
            "left_rows": left["rows"], "right_rows": right["rows"]}


def parity_table(direct: dict[str, dict], dbt: dict[str, dict], *, named_steps=DBT_ONLY_NAMED_STEPS) -> dict:
    """Compare two routes' relations by name.

    Names on both sides are compared. A name only the direct route has is ``only_direct``; a name
    only dbt has is ``only_dbt``, and it is EXPECTED only when it is one of ``named_steps`` (the
    dbt project's documented named intermediate steps): every other dbt-only relation is listed
    under ``unexpected_dbt``. Each side's own row counts are reported for those too.
    """
    shared = sorted(set(direct) & set(dbt))
    rows = [compare(direct[n], dbt[n], left_name=f"direct:{n}", right_name=f"dbt:{n}") for n in shared]
    only_direct, only_dbt = sorted(set(direct) - set(dbt)), sorted(set(dbt) - set(direct))
    unexpected = sorted(set(only_dbt) - set(named_steps))
    return {"relations": rows, "only_direct": only_direct, "only_dbt": only_dbt, "unexpected_dbt": unexpected,
            "direct_rows": {n: direct[n]["rows"] for n in only_direct}, "dbt_rows": {n: dbt[n]["rows"] for n in only_dbt},
            "all_equal": all(r["equal"] for r in rows) and not only_direct and not unexpected}


# -- model identity --------------------------------------------------------------------------


_RAW_OPEN, _RAW_CLOSE = "{% raw %}", "{% endraw %}"
# How ``fhir4ds.dbt.templates.raw_sql`` re-emits a literal endraw tag inside the SQL: the raw block is
# closed, the tag is emitted as a Jinja string, and the block is reopened.
_SEAM = re.compile(r"\{% endraw %\}\{\{ '(?P<tag>\{%-?\s*endraw\s*-?%\})' \}\}\{% raw %\}")


def normalize_sql(text: str) -> str:
    """Line endings to ``\\n``, trailing whitespace removed at the end of each line, trailing blank
    lines dropped. Nothing else: whitespace inside literals and quoted identifiers is SQL content."""
    lines = [line.rstrip() for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    return "\n".join(lines).rstrip("\n")


def unwrap_model_file(text: str) -> str:
    """The model SQL inside a generated model file.

    The generator writes Jinja header lines (the engine guard and the ``depends_on`` hints) and
    wraps the SQL in ``{% raw %}`` ... ``{% endraw %}``; a literal endraw tag inside the SQL is
    re-emitted as a string between two raw blocks (put back as the tag here). Only that wrapper is
    removed. A file without it is returned unchanged so a hand-written model can still be compared.
    """
    lines = normalize_sql(text).split("\n")
    if _RAW_OPEN not in lines or _RAW_CLOSE not in lines:
        return "\n".join(lines)
    start, end = lines.index(_RAW_OPEN) + 1, len(lines) - 1 - lines[::-1].index(_RAW_CLOSE)   # first open .. LAST close
    return _SEAM.sub(lambda m: m.group("tag"), "\n".join(lines[start:end]))


def model_identity(model_sql: str, file_text: str) -> dict:
    """Equal after unwrapping the generated file (and nothing else), with the first differing line
    and column when not."""
    left_lines = normalize_sql(model_sql).split("\n")
    right_lines = normalize_sql(unwrap_model_file(file_text)).split("\n")
    first = next((i for i, (x, y) in enumerate(zip(left_lines, right_lines, strict=False)) if x != y), None)
    if first is None and len(left_lines) != len(right_lines):
        first = min(len(left_lines), len(right_lines))          # one side has nothing left where the other goes on
    column = None
    if first is not None:
        x = left_lines[first] if first < len(left_lines) else ""
        y = right_lines[first] if first < len(right_lines) else ""
        column = next((j for j, (p, q) in enumerate(zip(x, y, strict=False)) if p != q), min(len(x), len(y)))
    return {"equal": first is None, "first_differing_line": first, "first_differing_column": column,
            "left_line": left_lines[first][:200] if first is not None and first < len(left_lines) else None,
            "right_line": right_lines[first][:200] if first is not None and first < len(right_lines) else None}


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
