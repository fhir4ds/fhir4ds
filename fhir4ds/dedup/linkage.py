"""FHIR R4 Linkage writer for temporal-dedup clusters (AMUX-142 slice 3).

Mirrors :mod:`fhir4ds.matching.linkage`'s writer pattern (canonical
storage key, deterministic ``sort_keys`` JSON, idempotent upsert with
noop / overwritten / created semantics) — MIRRORED rather than imported
because the matching writer is pairwise (``Patient/<a>|Patient/<b>` keyed,
``MatchResult``-typed) and cannot express an N-way resource cluster;
modifying ``fhir4ds/matching`` is out of scope for AMUX-142. Divergences
from the matching writer, all structural consequences of N-way clusters:

- storage key is the deterministic ``dedup_id`` (sha256 of sorted member
  ``(resourceType, id)`` pairs — :func:`survivorship.survivor_dedup_id`), not a pair key;
- ``item[0]`` = survivor (``type: source``); ``item[1..n]`` = every OTHER
  member as ``type: alternate`` (the survivor links the sources to
  itself; linking a resource to itself as its own alternate would be
  redundant);
- extension URL is the temporal-dedup URL with cluster evidence
  (dedupId / category / memberCount / windowRule).

Determinism doctrine: no wall-clock timestamps anywhere in the resource.
Deleting a cluster's row (:func:`delete_linkage`) fully reverts the merge
decision (survivor resources live with the caller — sources are never
touched).
"""

from __future__ import annotations

import hashlib
import json
import weakref
from typing import Any, Optional

import duckdb

from .pipeline import (
    POC_TROPONIN,
    VITAL_EXTENDED_WINDOW_LOINC,
    DedupRecord,
)
from .survivorship import survivor_dedup_id

__all__ = [
    "TEMPORAL_DEDUP_EXTENSION_URL",
    "DEDUP_LINKAGE_DDL",
    "build_linkage_resource",
    "infer_window_rule",
    "LegacyLinkageError",
    "create_dedup_linkage_table",
    "count_legacy_linkage_rows",
    "refuse_legacy_linkage",
    "upsert_dedup_linkage",
    "delete_linkage",
    "load_dedup_linkage_resources",
]

#: Extension URL carried by dedup Linkage resources (design §1.4). The
#: survivor resource itself carries the sibling ``.../dedup`` URL
#: (:data:`survivorship.DEDUP_EXTENSION_URL`).
TEMPORAL_DEDUP_EXTENSION_URL = (
    "http://fhir4ds.com/fhir/StructureDefinition/temporal-dedup"
)

DEDUP_LINKAGE_DDL = """
CREATE TABLE IF NOT EXISTS dedup_linkage (
    dedup_id VARCHAR PRIMARY KEY,
    resource JSON,
    category VARCHAR,
    member_count INTEGER
)
"""

_LOINC = "http://loinc.org"

#: AMUX-150 chunk A: per-type window-rule prefixes for the coded
#: medication/diagnostic types (category OTHER — the spellings keep the
#: Linkage windowRule vocabulary honest about WHAT merged).
_CHUNK_A_RULE_PREFIX: dict[str, str] = {
    "MedicationRequest": "MEDREQ",
    "MedicationDispense": "MEDDISP",
    "MedicationAdministration": "MEDADMIN",
    "DiagnosticReport": "DIAGRP",
}


def infer_window_rule(cluster: list[DedupRecord]) -> str:
    """Deterministic label for the Stage-2 rule that plausibly fired.

    Coarse by design (slice 2 does not record per-cluster rule identity):
    imprecise-signature spread in an OTHER cluster implies the §2b
    subsumption rule; LAB/VITAL clusters refine by the vendored window
    exception code sets (any-member, matching the escalation semantics).
    AMUX-150: homogeneous chunk-A clusters carry medication/report
    spellings instead of the generic OTHER_* labels.
    """
    category = cluster[0].category if cluster else "OTHER"
    signatures = {r.nd.signature if r.nd is not None else None
                  for r in cluster}
    rtypes = {r.rtype for r in cluster}
    if category == "OTHER":
        prefix = next(iter(rtypes)) in _CHUNK_A_RULE_PREFIX \
            and len(rtypes) == 1 \
            and _CHUNK_A_RULE_PREFIX[next(iter(rtypes))] or None
        suffix = "SUBSUMPTION" \
            if signatures & {"YEAR", "MONTH"} and len(signatures) > 1 \
            else "SAME_DATE"
        return f"{prefix}_{suffix}" if prefix else f"OTHER_{suffix}"
    if category == "LAB":
        for record in cluster:
            for system, code in record.code_keys:
                if system == _LOINC and code in POC_TROPONIN:
                    return "LAB_TROPONIN_5MIN"
        return "LAB_30MIN"
    # VITAL
    for record in cluster:
        for system, code in record.code_keys:
            if system == _LOINC and code in VITAL_EXTENDED_WINDOW_LOINC:
                return "VITAL_EXTENDED_30MIN"
    return "VITAL_5MIN"


def build_linkage_resource(
    dedup_id: str,
    survivor: DedupRecord,
    alternates: list[DedupRecord],
    category: str,
    window_rule: str,
) -> dict[str, Any]:
    """Build the deterministic N-way Linkage resource for one cluster."""
    if not alternates:
        raise ValueError("a dedup Linkage requires at least one alternate")
    items = [{"type": "source",
              "resource": {"reference": f"{survivor.rtype}/{survivor.rid}"}}]
    for member in sorted(alternates, key=lambda m: m.rid):
        items.append({"type": "alternate",
                      "resource": {"reference":
                                   f"{member.rtype}/{member.rid}"}})
    return {
        "resourceType": "Linkage",
        "id": dedup_id,
        "active": True,
        "item": items,
        "extension": [
            {
                "url": TEMPORAL_DEDUP_EXTENSION_URL,
                "extension": [
                    {"url": "dedupId", "valueString": dedup_id},
                    {"url": "category", "valueString": category},
                    {"url": "memberCount",
                     "valueInteger": 1 + len(alternates)},
                    {"url": "windowRule", "valueString": window_rule},
                ],
            }
        ],
    }


# FHIR4-55: the writer calls this once per CLUSTER, so a 900-record corpus with
# hundreds of clusters issued hundreds of `CREATE TABLE IF NOT EXISTS`
# statements (fhir4px measured 900-6,280 small statements per run at ~0.6 ms
# each). The DDL is idempotent per connection, so remember which connections
# have it instead of re-issuing it. WeakSet: a closed connection is collected,
# and a NEW connection (a fresh run) always gets its own create.
_DDL_APPLIED: "weakref.WeakSet" = weakref.WeakSet()


def create_dedup_linkage_table(conn: duckdb.DuckDBPyConnection) -> None:
    from ._conn import require_open_connection

    require_open_connection(conn, "create dedup linkage table")
    if conn in _DDL_APPLIED:
        return
    conn.execute(DEDUP_LINKAGE_DDL)
    _DDL_APPLIED.add(conn)


class LegacyLinkageError(RuntimeError):
    """``dedup_linkage`` holds rows whose dedup id was not computed from the
    ``(resourceType, id)`` identities in the row — state written by fhir4ds
    0.0.32 or earlier, whose id hashed bare resource ids. The message names
    the remedy (REV2C-006)."""


def _identities_of(resource: Any) -> Optional[list[list[str]]]:
    """The ``[[resourceType, id], ...]`` a stored Linkage row names."""
    if not isinstance(resource, dict) or not isinstance(resource.get("item"), list):
        return None
    identities = []
    for item in resource["item"]:
        reference = item.get("resource", {}).get("reference") if isinstance(item, dict) else None
        if not isinstance(reference, str) or "/" not in reference:
            return None
        rtype, rid = reference.rsplit("/", 1)
        identities.append([rtype, rid])
    return identities


def count_legacy_linkage_rows(conn: duckdb.DuckDBPyConnection) -> int:
    """Rows in ``dedup_linkage`` whose ``dedup_id`` disagrees with the id
    recomputed from the identities in their own Linkage (one streamed pass;
    rows written by this release always agree)."""
    create_dedup_linkage_table(conn)
    legacy = 0
    result = conn.execute("SELECT dedup_id, resource FROM dedup_linkage")
    while True:
        rows = result.fetchmany(5000)
        if not rows:
            return legacy
        for dedup_id, stored in rows:
            resource = json.loads(stored) if isinstance(stored, str) else stored
            identities = _identities_of(resource)
            if identities is None:
                legacy += 1
                continue
            digest = hashlib.sha256(
                json.dumps(sorted(identities)).encode("utf-8")).hexdigest()
            if f"dedup-{digest[:16]}" != dedup_id:
                legacy += 1


def refuse_legacy_linkage(conn: duckdb.DuckDBPyConnection) -> None:
    """Refuse to write next to persisted state of another id scheme."""
    legacy = count_legacy_linkage_rows(conn)
    if legacy:
        raise LegacyLinkageError(
            f"dedup_linkage holds {legacy} row(s) whose dedup id was not computed "
            "from (resourceType, id) — state written by fhir4ds 0.0.32 or "
            "earlier, whose id hashed bare resource ids; the two schemes are "
            "never mixed in one table. Rerun dedup from the SOURCE resources "
            "after fhir4ds.dedup.linkage.delete_linkage(conn) (deletes every "
            "Linkage row; audit rows name the old ids too), or drop the table."
        )


def upsert_dedup_linkage(
    conn: duckdb.DuckDBPyConnection,
    survivor: DedupRecord,
    alternates: list[DedupRecord],
    *,
    category: Optional[str] = None,
    window_rule: Optional[str] = None,
) -> dict[str, Any]:
    """Insert or update the Linkage row for one cluster.

    Returns ``{"action": "created" | "noop" | "overwritten", "dedup_id":
    ..., "resource": ...}`` — same contract as the matching writer: an
    identical stored resource is a no-op; any change (corpus drift) is an
    overwrite, keeping decision history in the audit table. Refuses with
    :class:`LegacyLinkageError` when the table holds another id scheme.
    """
    create_dedup_linkage_table(conn)
    refuse_legacy_linkage(conn)
    resource, params = build_linkage_row(survivor, alternates,
                                         category=category,
                                         window_rule=window_rule)
    dedup_id = params[0]
    existing = conn.execute(
        "SELECT resource FROM dedup_linkage WHERE dedup_id = ?", [dedup_id]
    ).fetchone()
    if existing is not None:
        if json.loads(existing[0]) == resource:
            return {"action": "noop", "dedup_id": dedup_id,
                    "resource": resource}
        action = "overwritten"
    else:
        action = "created"
    conn.execute(_LINKAGE_WRITE, params)
    return {"action": action, "dedup_id": dedup_id, "resource": resource}


#: One statement for every Linkage row (FHIR4-55). Shared by the single
#: upsert and the batched writer so the column order cannot drift.
_LINKAGE_WRITE = "INSERT OR REPLACE INTO dedup_linkage VALUES (?, ?, ?, ?)"


def build_linkage_row(survivor: DedupRecord, alternates: list[DedupRecord], *,
                      category: Optional[str] = None,
                      window_rule: Optional[str] = None
                      ) -> tuple[dict[str, Any], list]:
    """``(linkage_resource, bound_parameters)`` for one cluster (FHIR4-55).

    Pure: no I/O. Lets a caller that writes many clusters build every row
    first and then issue ONE ``executemany``, instead of a SELECT + INSERT per
    cluster (fhir4px measured 900-6,280 small statements per run).
    """
    dedup_id = survivor_dedup_id([survivor] + list(alternates))
    category = category or survivor.category
    window_rule = window_rule or infer_window_rule([survivor] +
                                                   list(alternates))
    resource = build_linkage_resource(dedup_id, survivor,
                                      sorted(alternates, key=lambda m: m.rid),
                                      category, window_rule)
    return resource, [dedup_id, json.dumps(resource, sort_keys=True),
                      category, 1 + len(alternates)]


def prefetch_linkage(conn: duckdb.DuckDBPyConnection,
                     dedup_ids: list[str],
                     chunk: int = 500) -> dict[str, str]:
    """``{dedup_id: stored_resource_json}`` in as few statements as possible.

    Replaces the per-cluster ``SELECT resource FROM dedup_linkage WHERE
    dedup_id = ?``. Chunked so a long corpus does not build one enormous IN
    list. Missing ids are simply absent from the result.
    """
    create_dedup_linkage_table(conn)
    out: dict[str, str] = {}
    ids = list(dedup_ids)
    for start in range(0, len(ids), max(1, chunk)):
        part = ids[start:start + chunk]
        placeholders = ", ".join("?" for _ in part)
        rows = conn.execute(
            f"SELECT dedup_id, resource FROM dedup_linkage "
            f"WHERE dedup_id IN ({placeholders})", part).fetchall()
        for dedup_id, resource in rows:
            out[dedup_id] = resource
    return out


def write_linkage_many(conn: duckdb.DuckDBPyConnection,
                       rows: list[list]) -> None:
    """Write many Linkage rows in one statement (FHIR4-55)."""
    if not rows:
        return
    create_dedup_linkage_table(conn)
    conn.executemany(_LINKAGE_WRITE, rows)


def delete_linkage(conn: duckdb.DuckDBPyConnection,
                   dedup_id: Optional[str] = None) -> int:
    """Delete one Linkage row (or ALL rows when ``dedup_id`` is None).

    Revert semantics (design §2d): deleting the cluster's Linkage fully
    reverts the merge decision — source resources were never touched.
    Returns rows deleted.
    """
    create_dedup_linkage_table(conn)
    if dedup_id is None:
        count = conn.execute(
            "SELECT count(*) FROM dedup_linkage").fetchone()[0]
        conn.execute("DELETE FROM dedup_linkage")
        return int(count)
    row = conn.execute(
        "SELECT count(*) FROM dedup_linkage WHERE dedup_id = ?",
        [dedup_id]).fetchone()[0]
    conn.execute("DELETE FROM dedup_linkage WHERE dedup_id = ?", [dedup_id])
    return int(row)


def load_dedup_linkage_resources(
    conn: duckdb.DuckDBPyConnection,
) -> list[dict[str, Any]]:
    """All stored dedup Linkage resources, ordered by dedup_id.

    Returns ``[]`` when nothing was ever linked — the table is created
    lazily by the first write, so the loader ensures existence first
    (same create-first precedent as :func:`delete_linkage`)."""
    from ._conn import require_open_connection

    require_open_connection(conn, "load dedup linkage resources")
    create_dedup_linkage_table(conn)
    rows = conn.execute(
        "SELECT resource FROM dedup_linkage ORDER BY dedup_id"
    ).fetchall()
    return [json.loads(r[0]) for r in rows]
