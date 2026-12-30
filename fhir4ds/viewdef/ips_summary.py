"""IPS ``$summary``: compose an International Patient Summary from a patient's resources.

The pipeline, and which standard does what:

    raw resources
        │  CQL      ``resources/ips/summary/grouping.cql``  — what belongs in each section
        ▼
    section assignment   (patient_id, section_code, resource_key)
        │  SQL      the period filter, where a period applies
        ▼
    IPS document Bundles
           SQL      ``resources/ips/summary/composer.json``  — the IPS 2.0.1 document shape
        │  SQL-on-FHIR   the IPS views read it back; ``ips.ips_conformance`` must be empty
        ▼
    rows

Nothing here makes a clinical decision in Python. The grouping is CQL, the period and the
assembly are SQL shipped as artifacts, and this module only wires them together.

Three things a caller must know:

* ``resolve()`` does not work inside a ViewDefinition in this engine, so the composer cites
  resources by a DERIVED ``urn:uuid`` and carries every referenced resource inside the Bundle.
  A reference to something that is not in the source table will not resolve.
* The IG defines no rule for what is *relevant* in a summary. The grouping library's rules are
  this project's documented defaults; a clinical team changes one define to change one section.
* Composition is not validation. The result is checked against the document's STRUCTURE
  (``ips.ips_conformance``); whether a Condition satisfies the IPS Condition profile needs the
  reference validator.
"""

from __future__ import annotations

import calendar
import json
import logging
import re
import threading
import weakref
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from functools import lru_cache
from typing import Any

from .ips_runner import IPS_DIR

logger = logging.getLogger(__name__)

SUMMARY_DIR = IPS_DIR / "summary"
GROUPING_CQL = SUMMARY_DIR / "grouping.cql"
COMPOSER_LIBRARY = SUMMARY_DIR / "composer.json"
VALUESET_BUNDLE = SUMMARY_DIR / "valuesets" / "enumerated-valuesets.json"

#: The schema the intermediate views are materialized into.
ASSIGNMENT_SCHEMA = "ips_summary"

#: The sixteen IPS 2.0.1 section codes, and the grouping defines that feed each one, with the
#: resource type each define yields. The composer knows only the codes.
SECTION_DEFINES: dict[str, tuple[tuple[str, str], ...]] = {
    "11450-4": (("Problems", "Condition"),),
    "48765-2": (("Allergies", "AllergyIntolerance"),),
    "10160-0": (("Medication Statements", "MedicationStatement"),
                ("Medication Requests", "MedicationRequest")),
    "11369-6": (("Immunizations", "Immunization"),),
    "30954-2": (("Diagnostic Reports", "DiagnosticReport"), ("Result Observations", "Observation")),
    "47519-4": (("Procedures", "Procedure"),),
    "46264-8": (("Medical Devices", "DeviceUseStatement"),),
    "42348-3": (("Advance Directives", "Consent"),),
    "104605-1": (("Alerts", "Flag"),),
    "47420-5": (("Functional Status", "ClinicalImpression"),),
    "11348-0": (("Past Problems", "Condition"),),
    "10162-6": (("Pregnancy", "Observation"),),
    # 81338-6 Patient Story is narrative-only by default: nothing is assigned to it.
    "18776-5": (("Care Plans", "CarePlan"), ("Immunization Recommendations", "ImmunizationRecommendation")),
    "29762-2": (("Social History", "Observation"),),
    "8716-3": (("Vital Signs", "Observation"),),
}

#: The sections whose content is an EVENT in time, so a period can reasonably bound it. The
#: others describe current status (problems, allergies, medications ...), where a period would
#: silently hide something that is still true.
EVENT_DATED_SECTIONS = frozenset({
    "11369-6", "30954-2", "47519-4", "8716-3", "29762-2", "10162-6",
})

#: Where a resource's "when" lives, tried in order. A resource with none of these is not
#: filtered by the period: a missing date is not evidence that something is out of range.
DATE_PATHS = (
    "$.effectiveDateTime", "$.effectivePeriod.start", "$.effectivePeriod.end",
    "$.occurrenceDateTime", "$.performedDateTime", "$.performedPeriod.start",
    "$.performedPeriod.end", "$.dateTime", "$.authoredOn", "$.recordedDate", "$.date",
)

#: The IG's `$summary` has no period parameter. This default makes ours behave as "everything",
#: so the window logic is exercised in production without changing any answer.
DEFAULT_PERIOD_YEARS = 999

#: The fhir4ds author and custodian the composer names by default.
DEFAULT_LANGUAGE = "en-US"
DEFAULT_TITLE = "International Patient Summary"


class IPSSummaryError(RuntimeError):
    """A summary could not be composed."""


@dataclass(frozen=True)
class IPSSummary:
    """One composed document."""

    patient_id: str
    bundle: dict[str, Any]
    #: References inside the document that name no carried entry (``Type/id`` or
    #: ``urn:uuid`` as written): the composer carries what the sections cite and
    #: up to three hops beyond, so a chain that goes further, or a reference to a
    #: resource scoped to another patient, is listed here instead of dangling
    #: silently.
    dangling_references: tuple[str, ...] = ()

    @property
    def composition(self) -> dict[str, Any]:
        first = self.bundle["entry"][0]["resource"]
        assert first["resourceType"] == "Composition", "the first entry must be the Composition"
        return first

    def section(self, code: str) -> dict[str, Any] | None:
        for section in self.composition.get("section", []):
            if section["code"]["coding"][0]["code"] == code:
                return section
        return None


def fhir_data_loader() -> Any:
    """``fhir4ds.cql.FHIRDataLoader``, reached the one way this package may reach it.

    ``viewdef`` sits below ``cql`` in the layering, so the one-way import contract
    (`fhir4ds/operations/tests/test_api_surface_contract.py`) holds everything under
    this directory — its tests included — to never import ``fhir4ds.cql`` by its
    absolute name. Importing it relatively, lazily, from here keeps a single site.
    """
    from ..cql.loader import FHIRDataLoader

    return FHIRDataLoader


# --------------------------------------------------------------------------- translation


@lru_cache(maxsize=4)
def _translated_grouping(cql_text: str) -> str:
    from ..cql.parser import parse_cql
    from ..cql.translator.translator import CQLToSQLTranslator

    return CQLToSQLTranslator().translate_library_to_sql(parse_cql(cql_text))


def _assignment_sql(*, patient_scoped: bool = False) -> str:
    """One view: (patient_id, section_code, resource_key) for every section.

    The translated library is a ``WITH`` holding one CTE per define, each yielding rows with
    ``patient_id`` and ``resource``. Every section's rows come from its defines' CTEs.

    The period bounds only the event-dated sections, and only a resource that HAS a date: a
    missing date is not evidence that something is out of range. Partial FHIR dates (``YYYY``
    or ``YYYY-MM``) on either the resource or the period expand to their inclusive calendar
    bounds so a partial event overlaps a day-precision window and a day-precision event falls
    inside a partial window. Spanning Period resources (``effectivePeriod``,
    ``performedPeriod``) overlap the window if their start..end range intersects it.
    """
    sql = _translated_grouping(GROUPING_CQL.read_text())
    final_select_idx = sql.rfind("SELECT * FROM")
    if final_select_idx == -1:
        raise IPSSummaryError(
            "translated IPS grouping SQL missing trailing 'SELECT * FROM' anchor"
        )
    head = sql[:final_select_idx].rstrip()
    if patient_scoped:
        if not head.startswith("WITH "):
            raise IPSSummaryError("translated IPS grouping SQL missing leading 'WITH ' clause")
        if "FROM resources r WHERE " not in head:
            raise IPSSummaryError(
                "translated IPS grouping SQL missing 'FROM resources r WHERE ' anchor"
            )
        scoped_body = head[len("WITH "):].replace(
            "FROM resources r WHERE ", "FROM _ips_src r WHERE "
        )
        if "FROM resources " in scoped_body:
            raise IPSSummaryError(
                "translated IPS grouping SQL retained unscoped 'FROM resources ' reference"
            )
        scoped_cte = (
            "WITH _ips_src AS MATERIALIZED (\n"
            "SELECT id, resourceType, resource, patient_ref FROM resources "
            "WHERE patient_ref = $patient_id\n"
            "),\n"
        )
        head = scoped_cte + scoped_body
    period_cte = (
        ",\n_ips_period(period_low, period_high) AS (\n"
        "SELECT\n"
        "    CASE WHEN length(p_s) = 4 THEN p_s || '-01-01'\n"
        "         WHEN length(p_s) = 7 THEN p_s || '-01'\n"
        "         ELSE substr(p_s, 1, 10) END,\n"
        "    CASE WHEN length(p_e) = 4 THEN p_e || '-12-31'\n"
        "         WHEN length(p_e) = 7 THEN p_e || '-31'\n"
        "         ELSE substr(p_e, 1, 10) END\n"
        "FROM (SELECT split_part(CAST($period_start AS VARCHAR), 'T', 1) AS p_s,\n"
        "             split_part(CAST($period_end AS VARCHAR), 'T', 1) AS p_e)\n"
        ")\n"
    )
    coalesce = ", ".join(f"json_extract_string(resource, '{p}')" for p in DATE_PATHS)
    period_end_coalesce = (
        "COALESCE(json_extract_string(resource, '$.effectivePeriod.end'), "
        "json_extract_string(resource, '$.performedPeriod.end'), "
        f"COALESCE({coalesce}))"
    )
    parts = []
    for code, defines in SECTION_DEFINES.items():
        for define, resource_type in defines:
            key = f"'{resource_type}/' || json_extract_string(resource, '$.id')"
            dated = code in EVENT_DATED_SECTIONS
            if dated:
                parts.append(
                    f"SELECT patient_id, '{code}' AS section_code, {key} AS resource_key\n"
                    f"FROM (SELECT patient_id, resource,"
                    f" split_part(COALESCE({coalesce}), 'T', 1) AS event_start_day,"
                    f" split_part({period_end_coalesce}, 'T', 1) AS event_end_day"
                    f' FROM "{define}")\n'
                    "CROSS JOIN _ips_period\n"
                    "WHERE event_start_day IS NULL OR ("
                    "(CASE WHEN length(event_end_day) = 4 THEN event_end_day || '-12-31'"
                    " WHEN length(event_end_day) = 7 THEN event_end_day || '-31'"
                    " ELSE substr(event_end_day, 1, 10) END) >= _ips_period.period_low"
                    " AND "
                    "(CASE WHEN length(event_start_day) = 4 THEN event_start_day || '-01-01'"
                    " WHEN length(event_start_day) = 7 THEN event_start_day || '-01'"
                    " ELSE substr(event_start_day, 1, 10) END) <= _ips_period.period_high)"
                )
            else:
                parts.append(
                    f"SELECT patient_id, '{code}' AS section_code, {key} AS resource_key\n"
                    f'FROM "{define}"'
                )
    return head + period_cte + "SELECT DISTINCT * FROM (\n" + "\nUNION ALL\n".join(parts) + "\n)"


def _bind(sql: str, **values: str) -> tuple[str, list[str]]:
    """Replace each ``$name`` with ``?``, returning the SQL and the values in placeholder order.

    DuckDB binds ``?`` positionally, in the order the placeholders appear in the SQL. A name
    that occurs several times therefore needs a value per occurrence, IN ORDER: an earlier
    version of this function grouped the values by name and silently filtered every
    event-dated section by an empty date window. So this walks the SQL once, left to right,
    respecting SQL string literals, quoted identifiers, and comments, and emits a value at each
    placeholder it meets.

    A dollar sign inside a string literal or quoted identifier, or not followed by an
    identifier (such as a JSON path ``$.id``), is not a placeholder and is left alone.
    """
    ordered: list[str] = []
    seen: set[str] = set()
    out: list[str] = []
    n = len(sql)
    i = 0

    def _check_comment(comment: str) -> None:
        # DuckDB counts a `$name` in a comment as a parameter and ignores a `?` in one, so a
        # placeholder in prose makes the counts disagree in a way nothing else would catch.
        if "?" in comment or re.search(r"\$[A-Za-z_]\w*", comment):
            raise IPSSummaryError(
                "the SQL mentions a parameter in a comment; DuckDB would count a `$name` there "
                f"and ignore a `?`, so the counts would not match: {comment.strip()[:60]!r}"
            )

    while i < n:
        ch = sql[i]
        # Single-quoted SQL string literal (with '' escape)
        if ch == "'":
            start = i
            i += 1
            while i < n:
                if sql[i] == "'":
                    i += 1
                    if i < n and sql[i] == "'":
                        i += 1
                    else:
                        break
                else:
                    i += 1
            out.append(sql[start:i])
            continue
        # Double-quoted SQL identifier (with "" escape)
        if ch == '"':
            start = i
            i += 1
            while i < n:
                if sql[i] == '"':
                    i += 1
                    if i < n and sql[i] == '"':
                        i += 1
                    else:
                        break
                else:
                    i += 1
            out.append(sql[start:i])
            continue
        # Line comment: -- ... \n (full-line or inline)
        if ch == "-" and i + 1 < n and sql[i + 1] == "-":
            end = sql.find("\n", i)
            if end == -1:
                end = n
            comment = sql[i:end]
            _check_comment(comment)
            out.append(comment)
            i = end
            continue
        # Block comment: /* ... */
        if ch == "/" and i + 1 < n and sql[i + 1] == "*":
            end = sql.find("*/", i + 2)
            end = n if end == -1 else end + 2
            comment = sql[i:end]
            _check_comment(comment)
            out.append(comment)
            i = end
            continue
        # Parameter placeholder: $name outside quotes/comments
        if ch == "$" and i + 1 < n and (sql[i + 1].isalpha() or sql[i + 1] == "_"):
            j = i + 2
            while j < n and (sql[j].isalnum() or sql[j] == "_"):
                j += 1
            name = sql[i + 1 : j]
            if name not in values:
                raise IPSSummaryError(
                    f"the SQL uses a parameter no value was given for: {sql[i:j]!r}"
                )
            seen.add(name)
            ordered.append(values[name])
            out.append("?")
            i = j
            continue
        out.append(ch)
        i += 1

    unused = sorted(set(values) - seen)
    if unused:
        raise IPSSummaryError(f"values were given for parameters the SQL does not use: {unused}")
    return "".join(out), ordered


# ------------------------------------------------------------------------------- valuesets

_WARMED_VALUESET_LOCK = threading.Lock()
_WARMED_VALUESET_CONNECTIONS: weakref.WeakKeyDictionary[Any, frozenset[str]] = (
    weakref.WeakKeyDictionary()
)


@lru_cache(maxsize=1)
def _shipped_valuesets() -> tuple[Any, ...]:
    from ..cql.dependency.types import ResolvedValueSet

    document = json.loads(VALUESET_BUNDLE.read_text())
    resolved = []
    for entry in document["entry"]:
        valueset = entry["resource"]
        resolved.append(ResolvedValueSet(
            url=valueset["url"],
            source_path=None,
            version=valueset.get("version"),
            name=valueset.get("name"),
            codes=[
                {"system": c["system"], "code": c["code"], "display": c.get("display", "")}
                for c in valueset["expansion"]["contains"]
            ],
            provenance="local_file",
        ))
    return tuple(resolved)


def load_ips_valuesets(con: Any) -> int:
    """Load the IPS ValueSets this library uses into the connection's membership caches.

    Idempotent: calling this repeatedly on the same connection does not append duplicate rows
    to ``valueset_codes``. Only ValueSets not yet present in ``valueset_codes`` are inserted;
    if the table already holds them (e.g. from a persisted database), the connection's
    in-memory membership cache is warmed once without modifying the table.

    Only the ValueSets whose codes the IG enumerates are shipped as expansions. The large IPS
    bindings (problems, procedures, medications ...) are intensional — every descendant of a
    SNOMED concept — and no grouping rule depends on them; expanding those is a terminology
    service's job.
    """
    resolved = _shipped_valuesets()
    shipped_urls = frozenset(vs.url for vs in resolved)

    with _WARMED_VALUESET_LOCK:
        weakref_supported = True
        try:
            warmed = _WARMED_VALUESET_CONNECTIONS.get(con, frozenset())
        except TypeError as exc:
            logger.debug(
                "Connection %s is not weak-referenceable for IPS valueset warmup cache: %s",
                type(con).__name__,
                exc,
            )
            weakref_supported = False
            warmed = frozenset()

        if weakref_supported and shipped_urls <= warmed:
            return 0

        loader = fhir_data_loader()(con)
        existing_urls: set[str] = set()
        if loader.valueset_table_exists():
            placeholders = ", ".join("?" for _ in shipped_urls)
            url_list = sorted(shipped_urls)
            rows = con.execute(
                f"SELECT DISTINCT valueset_url FROM valueset_codes WHERE valueset_url IN ({placeholders})",
                url_list,
            ).fetchall()
            existing_urls = {row[0] for row in rows}

        missing = [vs for vs in resolved if vs.url not in existing_urls]
        loaded = loader.load_valuesets(missing) if missing else 0
        newly_loaded_urls = {vs.url for vs in missing}
        to_warm = sorted((shipped_urls - warmed) - newly_loaded_urls)
        if to_warm:
            loader._refresh_in_valueset_udf("valueset_codes", urls=to_warm)

        if weakref_supported:
            try:
                _WARMED_VALUESET_CONNECTIONS[con] = warmed | shipped_urls
            except TypeError as exc:
                logger.debug(
                    "Connection %s could not be stored in IPS valueset warmup cache: %s",
                    type(con).__name__,
                    exc,
                )
        return loaded


def ips_valueset_cache() -> dict[str, set[tuple[str, str]]]:
    """The shipped expansions as a ``create_connection(valueset_cache=...)`` dictionary."""
    cache: dict[str, set[tuple[str, str]]] = {}
    document = json.loads(VALUESET_BUNDLE.read_text())
    for entry in document["entry"]:
        valueset = entry["resource"]
        cache[valueset["url"]] = {
            (c["system"], c["code"]) for c in valueset["expansion"]["contains"]
        }
    return cache


def _normalize_period_bound(name: str, value: str, *, end: bool) -> str:
    """Validate a FHIR date (YYYY, YYYY-MM or YYYY-MM-DD) and expand to an ISO day bound."""
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}(-\d{2}){0,2}", value, re.ASCII):
        raise IPSSummaryError(
            f"{name} must be a FHIR date (YYYY, YYYY-MM or YYYY-MM-DD); got {value!r}"
        )
    parts = [int(part) for part in value.split("-")]
    year = parts[0]
    try:
        if len(parts) == 1:
            return date(year, 12, 31).isoformat() if end else date(year, 1, 1).isoformat()
        month = parts[1]
        if len(parts) == 2:
            day = calendar.monthrange(year, month)[1] if end else 1
            return date(year, month, day).isoformat()
        return date(year, month, parts[2]).isoformat()
    except ValueError as exc:
        raise IPSSummaryError(f"{name} is not a valid calendar date: {value!r}") from exc


# ------------------------------------------------------------------------------- compose


def prepare(
    con: Any,
    *,
    period_start: str | None = None,
    period_end: str | None = None,
    patient_id: str | None = None,
) -> None:
    """Materialize ``ips_summary.assignment`` (a table) over ``resources`` on this connection.

    Args:
        con: A connection with the fhir4ds UDFs and a ``resources`` table.
        period_start, period_end: inclusive FHIR dates (``YYYY``, ``YYYY-MM`` or
            ``YYYY-MM-DD``) bounding the event-dated sections.
        patient_id: optional single-patient scope; when supplied, only that patient's rows
            are scanned from ``resources``.
    """
    explicit_both = period_start is not None and period_end is not None
    raw_start = period_start
    raw_end = period_end
    if period_start is None or period_end is None:
        end = datetime.now(timezone.utc)
        start = end - timedelta(days=DEFAULT_PERIOD_YEARS * 365.25)
        if period_end is None:
            period_end = end.date().isoformat()
        if period_start is None:
            period_start = start.date().isoformat()
    norm_start = _normalize_period_bound("period_start", period_start, end=False)
    norm_end = _normalize_period_bound("period_end", period_end, end=True)
    if explicit_both and norm_start > norm_end:
        raise IPSSummaryError(
            f"period_start ({raw_start!r}) must not be after period_end ({raw_end!r})"
        )
    if norm_start > norm_end:
        # One bound was given and the other derived; the derived one is still a
        # real date, and silently narrowing the window to a day emptied every
        # event-dated section.
        other = "today" if raw_end is None else f"{DEFAULT_PERIOD_YEARS} years before today"
        raise IPSSummaryError(
            f"period_start ({raw_start!r}, derived {period_start!r}) must not be after "
            f"period_end ({raw_end!r}, derived {period_end!r}): the given bound is beyond "
            f"the derived one ({other})"
        )
    con.execute(f"CREATE SCHEMA IF NOT EXISTS {ASSIGNMENT_SCHEMA}")
    bind_params: dict[str, str] = {"period_start": norm_start, "period_end": norm_end}
    if patient_id is not None:
        bind_params["patient_id"] = patient_id
    sql, values = _bind(
        _assignment_sql(patient_scoped=patient_id is not None), **bind_params
    )
    # A TABLE, not a view: a view definition cannot take bound parameters, and the period is
    # bound rather than spliced into the SQL as text.
    con.execute(f"CREATE OR REPLACE TABLE {ASSIGNMENT_SCHEMA}.assignment AS {sql}", values)


_COMPOSER_CALL_ANCHOR = (
    "WHERE r.resourceType = 'Patient'\n"
    "      AND COALESCE(r.patient_ref, r.id) IS NOT NULL"
)
_COMPOSER_SCOPED_ANCHOR = "WHERE resourceType NOT IN ('Patient', 'Composition')"
_COMPOSER_GROUP_ANCHOR = "GROUP BY c.patient_id, cp.resource"


def compose(
    con: Any,
    *,
    patient_id: str | None = None,
    timestamp: str | None = None,
    period_start: str | None = None,
    period_end: str | None = None,
    language: str = DEFAULT_LANGUAGE,
    title: str = DEFAULT_TITLE,
) -> list[IPSSummary]:
    """Compose an IPS document Bundle for one patient, or for every patient in ``resources``.

    The source table must already hold the patient's resources; this never fetches anything.
    The same input and the same ``timestamp`` give byte-identical documents.
    """
    if not isinstance(language, str) or not language.strip():
        raise IPSSummaryError(f"language must be a non-empty string; got {language!r}")
    if not isinstance(title, str) or not title.strip():
        raise IPSSummaryError(f"title must be a non-empty string; got {title!r}")
    # QA-D05-004: ensure the shipped IPS ValueSets (Pregnancy EDD & Outcome) are warmed
    # before running grouping.cql. Fast-path no-op once warmed on this connection.
    load_ips_valuesets(con)
    prepare(con, period_start=period_start, period_end=period_end, patient_id=patient_id)
    sql = _composer_sql()
    if sql.count(_COMPOSER_GROUP_ANCHOR) != 1:
        raise IPSSummaryError(
            f"IPS composer SQL drifted: expected exactly 1 {_COMPOSER_GROUP_ANCHOR!r} anchor"
        )
    if patient_id is not None:
        if sql.count(_COMPOSER_CALL_ANCHOR) != 1:
            raise IPSSummaryError("IPS composer SQL drifted: missing patient call anchor")
        if sql.count(_COMPOSER_SCOPED_ANCHOR) != 1:
            raise IPSSummaryError("IPS composer SQL drifted: missing scoped_resources anchor")
        sql = sql.replace(
            _COMPOSER_CALL_ANCHOR,
            _COMPOSER_CALL_ANCHOR + "\n      AND COALESCE(r.patient_ref, r.id) = $patient_id",
        )
        sql = sql.replace(
            _COMPOSER_SCOPED_ANCHOR,
            _COMPOSER_SCOPED_ANCHOR + "\n      AND (patient_ref IS NULL OR patient_ref = $patient_id)",
        )
        sql = sql.replace(
            _COMPOSER_GROUP_ANCHOR,
            "WHERE c.patient_id = $patient_id\n" + _COMPOSER_GROUP_ANCHOR,
        )
    parameters = {"timestamp": timestamp or now_timestamp(), "language": language, "title": title}
    if patient_id is not None:
        parameters["patient_id"] = patient_id
    sql, values = _bind(sql, **parameters)
    rows = con.execute(sql, values).fetchall()
    if patient_id is not None and not rows:
        raise IPSSummaryError(f"no resources found for patient {patient_id!r}: nothing to summarise")
    summaries = []
    for row in rows:
        bundle = json.loads(row[1])
        dangling = _dangling_references(bundle)
        if dangling:
            logger.warning(
                "IPS $summary for patient %s carries %d reference(s) to resources the "
                "document does not contain: %s",
                row[0],
                len(dangling),
                ", ".join(dangling[:10]) + (" ..." if len(dangling) > 10 else ""),
            )
        summaries.append(
            IPSSummary(patient_id=row[0], bundle=bundle, dangling_references=tuple(dangling))
        )
    return summaries


#: The same reference grammar the composer's ``carried`` CTE matches: a
#: ``Type/id`` tail (relative or absolute, without a version suffix) or a
#: lower-cased ``urn:uuid``.
_REFERENCE_TAIL = re.compile(r"(?:^|/)([A-Z][A-Za-z]+/[A-Za-z0-9.\-]+)$")
_VERSION_SUFFIX = re.compile(r"/_history/[A-Za-z0-9.\-]+$")


def _reference_key(reference: str) -> str | None:
    if reference.lower().startswith("urn:uuid:"):
        return reference.lower()
    tail = _REFERENCE_TAIL.search(_VERSION_SUFFIX.sub("", reference))
    return tail.group(1) if tail else None


def _dangling_references(bundle: dict[str, Any]) -> list[str]:
    """References in ``bundle`` that name no entry of ``bundle`` (sorted, unique)."""
    carried: set[str] = set()
    entries = bundle.get("entry") or []
    for entry in entries:
        full_url = entry.get("fullUrl")
        if isinstance(full_url, str):
            carried.add(full_url.lower())
        resource = entry.get("resource") or {}
        if resource.get("resourceType") and resource.get("id"):
            carried.add(f"{resource['resourceType']}/{resource['id']}")
    dangling: list[str] = []
    stack: list[Any] = [entry.get("resource") for entry in entries]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            for key, value in node.items():
                if key == "reference" and isinstance(value, str):
                    key_form = _reference_key(value)
                    if key_form and key_form not in carried and key_form not in dangling:
                        dangling.append(key_form)
                else:
                    stack.append(value)
        elif isinstance(node, list):
            stack.extend(node)
    return sorted(dangling)


def now_timestamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


@lru_cache(maxsize=1)
def _composer_sql() -> str:
    """The composer's SQL, decoded directly from its static Library asset."""
    import base64

    library = json.loads(COMPOSER_LIBRARY.read_text())
    if library.get("resourceType") != "Library":
        raise IPSSummaryError("the IPS composer asset must be a FHIR Library")
    contents = library.get("content")
    if not isinstance(contents, list) or not contents:
        raise IPSSummaryError("the IPS composer Library must hold a content attachment")
    content = contents[0]
    if content.get("contentType") != "application/sql":
        raise IPSSummaryError("the IPS composer Library must hold application/sql")
    data = content.get("data")
    if not isinstance(data, str) or not data:
        raise IPSSummaryError("the IPS composer Library must carry base64 SQL data")
    return base64.b64decode(data).decode()
