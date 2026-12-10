"""What a projected population cell MEANS — "no value" is a null TEST, not identity.

A missing string cell does not arrive as ``None`` on every supported DuckDB/pandas
combination. Under DuckDB 2.0 + pandas 3 a column of strings is inferred to pandas'
new ``str`` dtype, whose missing marker is ``float('nan')``; under DuckDB 1.5.x +
pandas 1/2 the same SQL NULL arrives as ``None``. The SQL answer is identical — only
the Python-side marker moved — so a test that means "this row has no value" must ask
that, never compare the cell against ``None`` (which reads as ``'nan'`` once it is
stringified, and as truthy once it is ``bool()``-ed).

This mirrors the product-side :func:`fhir4ds.dqm.evaluator._cell_is_absent`; the
product uses ``pd.isna`` for the same reason (v0.0.29 QA-D09-004).
"""

from __future__ import annotations

from typing import Any

import pandas as pd


def cell_is_absent(value: Any) -> bool:
    """Whether a projected cell holds no value at all.

    ``None``, ``nan``, ``pd.NA`` and ``NaT`` are one answer. Structured cells
    (dict/list/tuple/set) are values even when empty, and a genuine ``False``/``0``/``''``
    is a value, not an absence — ``pd.isna`` on a structure is element-wise rather than
    scalar, so structures are excluded before the test.
    """
    if value is None:
        return True
    if isinstance(value, (dict, list, tuple, set)):
        return False
    try:
        return bool(pd.isna(value))
    except (TypeError, ValueError):
        return False
