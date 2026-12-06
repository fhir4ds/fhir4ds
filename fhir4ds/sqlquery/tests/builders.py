"""Builders for the Library fixtures the SQLQuery contract tests share.

A ``Library`` resource is verbose (base64 ``content``, profile canonical, type
coding, ``status``), and several test modules need the same one; keeping the
builder here avoids three drifting copies.
"""

from __future__ import annotations

import base64
from typing import Any, Dict, List, Optional

SQLQUERY_PROFILE = "http://hl7.org/fhir/uv/sql-on-fhir/StructureDefinition/SQLQuery"


def b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def sqlquery_dict(
    *,
    url: str,
    sql: str,
    related: Optional[List[Dict[str, Any]]] = None,
    params: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """A minimal, profile-conformant SQLQuery Library named ``url``."""
    lib: Dict[str, Any] = {
        "resourceType": "Library",
        "id": url.split("/")[-1] if "/" in url else url,
        "url": url,
        "meta": {"profile": [SQLQUERY_PROFILE]},
        "status": "active",
        "type": {"coding": [{"code": "sql-query"}]},
        "content": [{"contentType": "application/sql", "data": b64(sql)}],
    }
    if related:
        lib["relatedArtifact"] = related
    if params:
        lib["parameter"] = params
    return lib


__all__ = ["b64", "sqlquery_dict", "SQLQUERY_PROFILE"]
