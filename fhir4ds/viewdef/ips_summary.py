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

import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from typing import Any

from .ips_runner import IPS_DIR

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


# --------------------------------------------------------------------------- translation


@lru_cache(maxsize=4)
def _translated_grouping(cql_text: str) -> str:
    from ..cql.parser import parse_cql
    from ..cql.translator.translator import CQLToSQLTranslator

    return CQLToSQLTranslator().translate_library_to_sql(parse_cql(cql_text))


def _assignment_sql() -> str:
    """One view: (patient_id, section_code, resource_key) for every section.

    The translated library is a ``WITH`` holding one CTE per define, each yielding rows with
    ``patient_id`` and ``resource``. Every section's rows come from its defines' CTEs.

    The period bounds only the event-dated sections, and only a resource that HAS a date: a
    missing date is not evidence that something is out of range.
    """
    sql = _translated_grouping(GROUPING_CQL.read_text())
    head = sql[: sql.rfind("SELECT * FROM")]
    coalesce = ", ".join(f"json_extract_string(resource, '{p}')" for p in DATE_PATHS)
    parts = []
    for code, defines in SECTION_DEFINES.items():
        for define, resource_type in defines:
            key = f"'{resource_type}/' || json_extract_string(resource, '$.id')"
            dated = code in EVENT_DATED_SECTIONS
            parts.append(
                f"SELECT patient_id, '{code}' AS section_code, {key} AS resource_key\n"
                f"FROM (SELECT patient_id, resource, COALESCE({coalesce}) AS event_date"
                f' FROM "{define}")'
                + (" WHERE event_date IS NULL OR (substr(event_date, 1, 10) >= $period_start"
                   " AND substr(event_date, 1, 10) <= $period_end)" if dated else "")
            )
    return head + "SELECT DISTINCT * FROM (\n" + "\nUNION ALL\n".join(parts) + "\n)"


def _bind(sql: str, **values: str) -> tuple[str, list[str]]:
    """Replace each ``$name`` with ``?``, returning the SQL and the values in placeholder order.

    DuckDB binds ``?`` positionally, in the order the placeholders appear in the SQL. A name
    that occurs several times therefore needs a value per occurrence, IN ORDER: an earlier
    version of this function grouped the values by name and silently filtered every
    event-dated section by an empty date window. So this walks the SQL once, left to right,
    and emits a value at each placeholder it meets.

    A dollar sign that is not followed by a word (a JSON path such as ``$.id``) is not a
    placeholder and is left alone.
    """
    import re

    ordered: list[str] = []
    seen: set[str] = set()
    # DuckDB counts a `$name` in a comment as a parameter and ignores a `?` in one, so a
    # placeholder in prose makes the counts disagree in a way nothing else would catch.
    for line in sql.splitlines():
        stripped = line.strip()
        if stripped.startswith("--") and ("?" in stripped or re.search(r"\$\w+", stripped)):
            raise IPSSummaryError(
                "the SQL mentions a parameter in a comment; DuckDB would count a `$name` there "
                f"and ignore a `?`, so the counts would not match: {stripped[:60]!r}"
            )
    pattern = re.compile(r"\$(\w+)")

    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        if name not in values:
            raise IPSSummaryError(
                f"the SQL uses a parameter no value was given for: {match.group(0)!r}"
            )
        seen.add(name)
        ordered.append(values[name])
        return "?"

    bound = pattern.sub(replace, sql)
    unused = sorted(set(values) - seen)
    if unused:
        raise IPSSummaryError(f"values were given for parameters the SQL does not use: {unused}")
    return bound, ordered


# ------------------------------------------------------------------------------- valuesets


def load_ips_valuesets(con: Any) -> int:
    """Load the IPS ValueSets this library uses into the connection's membership caches.

    Only the ValueSets whose codes the IG enumerates are shipped as expansions. The large IPS
    bindings (problems, procedures, medications ...) are intensional — every descendant of a
    SNOMED concept — and no grouping rule depends on them; expanding those is a terminology
    service's job.
    """
    from ..cql.dependency.types import ResolvedValueSet
    from ..cql.loader import FHIRDataLoader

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
    return FHIRDataLoader(con).load_valuesets(resolved)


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


# ------------------------------------------------------------------------------- compose


def prepare(con: Any, *, period_start: str | None = None, period_end: str | None = None) -> None:
    """Materialize ``ips_summary.assignment`` (a table) over ``resources`` on this connection.

    Args:
        con: A connection with the fhir4ds UDFs and a ``resources`` table.
        period_start, period_end: inclusive ISO dates bounding the event-dated sections.
    """
    if period_start is None or period_end is None:
        end = datetime.now(timezone.utc)
        start = end - timedelta(days=DEFAULT_PERIOD_YEARS * 365.25)
        period_end = period_end or end.date().isoformat()
        period_start = period_start or start.date().isoformat()
    con.execute(f"CREATE SCHEMA IF NOT EXISTS {ASSIGNMENT_SCHEMA}")
    sql, values = _bind(_assignment_sql(), period_start=period_start, period_end=period_end)
    # A TABLE, not a view: a view definition cannot take bound parameters, and the period is
    # bound rather than spliced into the SQL as text.
    con.execute(f"CREATE OR REPLACE TABLE {ASSIGNMENT_SCHEMA}.assignment AS {sql}", values)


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
    prepare(con, period_start=period_start, period_end=period_end)
    sql = _composer_sql()
    sql = sql.replace(
        "GROUP BY c.patient_id, cp.resource",
        ("WHERE c.patient_id = $patient_id\n" if patient_id is not None else "")
        + "GROUP BY c.patient_id, cp.resource",
    )
    parameters = {"timestamp": timestamp or now_timestamp(), "language": language, "title": title}
    if patient_id is not None:
        parameters["patient_id"] = patient_id
    sql, values = _bind(sql, **parameters)
    rows = con.execute(sql, values).fetchall()
    if patient_id is not None and not rows:
        raise IPSSummaryError(f"no resources found for patient {patient_id!r}: nothing to summarise")
    return [IPSSummary(patient_id=row[0], bundle=json.loads(row[1])) for row in rows]


def now_timestamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _composer_sql() -> str:
    """The composer's SQL, read from its Library and validated as a SQLQuery."""
    import base64

    from ..sqlquery.parser import parse_sqlquery

    library = json.loads(COMPOSER_LIBRARY.read_text())
    parse_sqlquery(library)
    content = library["content"][0]
    if content["contentType"] != "application/sql":
        raise IPSSummaryError("the IPS composer Library must hold application/sql")
    return base64.b64decode(content["data"]).decode()
