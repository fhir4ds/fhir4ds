"""Expected facts and expected populations, derived from SOURCE files only.

Sources: the tier's raw CSV (Synthea v4) and the generator's own FHIR resources. Nothing
here reads DQM, converter or engine output; a measure engine's answer is *compared* to
what this module derives.

The population rules are restatements of the measures' own definitions, written for the
data Synthea produces:

* **CMS125** ``CMS125FHIRBreastCancerScreening`` — Initial Population: age in years at the
  end of the measurement period in [42, 74], ``Patient.sex = '248152002'`` and a qualifying.
  ``Patient.sex`` is a QI-Core element that reads the ``us-core-sex`` EXTENSION, not the FHIR
  ``gender`` element; Synthea writes ``us-core-birthsex`` and no ``us-core-sex``, so on a Synthea
  tier this leg is false for everyone and the initial population is 0 however many women there
  are (measured on smoke100: 48 of 100 patients have ``gender = female``; ``facts`` records both
  counts). Reading ``gender`` here instead would derive 11 members that the measure does not have.
  encounter (``AdultOutpatientEncounters."Qualifying Encounters"``).
* **CMS50** ``CMS50FHIRCRLReceiptofSpecialistReport`` — Initial Population: (an encounter
  from the named value sets during the period, or a performed intervention procedure), and
  a referral (``ServiceRequest`` in "Referral", ``active``/``completed``, ``intent order``)
  authored in the first ten months. No top-level ``ServiceRequest`` makes the referral leg false.

The conclusion for CMS50 on a Synthea v4 tier rests on the referral leg: the export has no TOP-LEVEL
``ServiceRequest``. It does carry *contained* ones (``id "referral"``, ``status completed``, ``intent order``,
no ``code``, no ``authoredOn``, nested inside other resources); they cannot match the "Referral" value set or
the authoredOn window, and ``facts.contained_service_requests`` records how many there are.

A Boolean that depends on a value set the checkout does not carry is ``None`` (unknown),
and any count that depends on a ``None`` is ``None`` with the reason — never a zero.
Three-valued logic keeps the decided cases decided: with no top-level ``ServiceRequest``
the referral leg of CMS50 is false whatever the value sets say.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
from pathlib import Path
from typing import Any

from rt_b import reconcile

from .crosswalk import csv_patients, patient_id_of
from .digest import counts_by_type

PERIOD = {"start": "2026-01-01T00:00:00.0", "end": "2026-12-31T00:00:00.0", "rule": "Measurement Period parameter given to every run of this tier"}
_PERIOD = (dt.date(2026, 1, 1), dt.date(2026, 12, 31))
_REFERRAL_LAST_DAY = dt.date(2026, 10, 31)
_MAMMOGRAPHY_FIRST_DAY = dt.date(2024, 10, 1)
_SNOMED = "http://snomed.info/sct"
US_CORE_SEX = "http://hl7.org/fhir/us/core/StructureDefinition/us-core-sex"
US_CORE_BIRTHSEX = "http://hl7.org/fhir/us/core/StructureDefinition/us-core-birthsex"
FEMALE = "248152002"


def qicore_sex(patient: dict[str, Any]) -> str | None:
    """``Patient.sex`` as the QI-Core model defines it: the ``valueCode`` of the ``us-core-sex`` extension."""
    for extension in patient.get("extension") or []:
        if isinstance(extension, dict) and extension.get("url") == US_CORE_SEX:
            return extension.get("valueCode")
    return None
_CPT = "http://www.ama-assn.org/go/cpt"
# CPT codes the CMS50 library names as literals (not through a value set).
_CMS50_LITERAL_CPT = ("96112", "96156", "96136", "96138", "90839")

# Value sets each criterion reads, by oid (the NLM canonical url ends in the oid).
VALUESETS: dict[str, dict[str, tuple[str, ...]]] = {
    "CMS125": {
        "qualifying_encounter": (
            "2.16.840.1.113883.3.464.1003.101.12.1001",  # Office Visit
            "2.16.840.1.113883.3.526.3.1240",  # Annual Wellness Visit
            "2.16.840.1.113883.3.464.1003.101.12.1025",  # Preventive Care Services Established Office Visit, 18 and Up
            "2.16.840.1.113883.3.464.1003.101.12.1023",  # Preventive Care Services Initial Office Visit, 18 and Up
            "2.16.840.1.113883.3.464.1003.101.12.1016",  # Home Healthcare Services
            "2.16.840.1.113883.3.464.1003.101.12.1089",  # Virtual Encounter
            "2.16.840.1.113883.3.464.1003.101.12.1080",  # Telephone Visits
        ),
        "mammography": ("2.16.840.1.113883.3.464.1003.108.12.1018",),
    },
    "CMS50": {
        "encounter": (
            "2.16.840.1.113883.3.464.1003.101.12.1001",  # Office Visit
            "2.16.840.1.113883.3.526.3.1285",  # Ophthalmological Services
            "2.16.840.1.113883.3.464.1003.101.12.1025",  # Preventive Care Services Established Office Visit, 18 and Up
            "2.16.840.1.113883.3.464.1003.101.12.1022",  # Preventive Care Services, Initial Office Visit, 0 to 17
            "2.16.840.1.113883.3.464.1003.101.12.1023",  # Preventive Care Services Initial Office Visit, 18 and Up
            "2.16.840.1.113883.3.464.1003.101.12.1024",  # Preventive Care, Established Office Visit, 0 to 17
        ),
        "intervention": (
            "2.16.840.1.113883.3.526.3.1023",  # Behavioral/Neuropsych Assessment
            "2.16.840.1.113883.3.526.3.1492",  # Psych Visit Diagnostic Evaluation (review F-10)
        ),
        "referral": ("2.16.840.1.113883.3.464.1003.101.12.1046",),  # Referral
        "consultant_report": ("2.16.840.1.113883.3.464.1003.121.12.1006",),  # Consultant Report
    },
}
MEASURE_IDS = ("CMS125", "CMS50")
# The value-set expansions the checkout carries (an ordinary committed tree); relative to the repository root.
VALUESET_DIR = Path("tests/data/ecqm-content-qicore-2025/input/vocabulary/valueset/external")
POPULATIONS = ("initial_population", "denominator", "numerator", "denominator_exclusions")


# --- three-valued logic -----------------------------------------------------------------------


def and3(*values: bool | None) -> bool | None:
    if any(v is False for v in values):
        return False
    return None if any(v is None for v in values) else True


def or3(*values: bool | None) -> bool | None:
    if any(v is True for v in values):
        return True
    return None if any(v is None for v in values) else False


# --- value sets --------------------------------------------------------------------------------


def checkout_valuesets(repo_root: Path) -> dict[str, frozenset[tuple[str, str]] | None]:
    """The expansions from the checkout's own value-set directory (all unknown when it is absent)."""
    return load_valuesets(repo_root / VALUESET_DIR if (repo_root / VALUESET_DIR).is_dir() else None)


def valueset_status(expansions: dict[str, frozenset[tuple[str, str]] | None]) -> dict[str, Any]:
    known = sum(1 for v in expansions.values() if v is not None)
    return {
        "directory": VALUESET_DIR.as_posix() if known else None,
        **({} if known else {"directory_reason": "the checkout carries no expansions"}),
        "known": known,
        "unknown": sorted(o for o, v in expansions.items() if v is None),
    }


def load_valuesets(directory: Path | None) -> dict[str, frozenset[tuple[str, str]] | None]:
    """``oid -> {(system, code)}`` for every value set above, or ``None`` when absent."""
    out: dict[str, frozenset[tuple[str, str]] | None] = {}
    for groups in VALUESETS.values():
        for oids in groups.values():
            for oid in oids:
                out[oid] = None
                if directory is None:
                    continue
                for candidate in (Path(directory) / f"valueset-{oid}.json", Path(directory) / f"{oid}.json"):
                    if candidate.is_file():
                        contains = json.loads(candidate.read_text()).get("expansion", {}).get("contains", [])
                        out[oid] = frozenset((c.get("system"), c.get("code")) for c in contains)
                        break
    return out


def expansion_pairs(path: Path) -> list[list[str | None]] | None:
    """The ``(system, code)`` pairs of a ValueSet file's expansion, sorted; ``None`` when the file is absent.

    The pairs are exactly what ``load_valuesets`` reads, so their digest identifies the expansion a
    gold derivation and a measure run both saw (PR136-R01/R03).
    """
    if not Path(path).is_file():
        return None
    contains = json.loads(Path(path).read_text()).get("expansion", {}).get("contains", [])
    return sorted([c.get("system"), c.get("code")] for c in contains)


def expansion_digest(path: Path) -> str | None:
    pairs = expansion_pairs(path)
    return None if pairs is None else hashlib.sha256(reconcile.canonical_json(pairs).encode("utf-8")).hexdigest()


class Membership:
    """Answers "is this coding in value set X" from loaded expansions, or ``None``."""

    def __init__(self, expansions: dict[str, frozenset[tuple[str, str]] | None]) -> None:
        self._expansions = expansions

    def any(self, codings: list[dict[str, Any]], measure: str, criterion: str) -> bool | None:
        oids = VALUESETS[measure][criterion]
        known = [self._expansions[oid] for oid in oids]
        if any(k is None for k in known):
            return None
        pairs = {(c.get("system"), c.get("code")) for c in codings}
        return any(pair in expansion for expansion in known if expansion for pair in pairs)


# --- temporal helpers --------------------------------------------------------------------------


def age_in_years(birth: dt.date, at: dt.date) -> int:
    """CQL ``AgeInYearsAt``: completed calendar years (a Feb 29 birthday falls on Feb 28)."""
    years = at.year - birth.year
    if birth.month == 2 and birth.day == 29:
        leap = at.year % 4 == 0 and (at.year % 100 != 0 or at.year % 400 == 0)
        anniversary = dt.date(at.year, 2, 29 if leap else 28)
    else:
        anniversary = birth.replace(year=at.year)
    return years - (at < anniversary)


def _day(value: str | None) -> dt.date | None:
    return dt.date.fromisoformat(value[:10]) if isinstance(value, str) and len(value) >= 10 else None


def _during_period(start: str | None, end: str | None) -> bool | None:
    """``[start, end] during day of`` the period (an open end reaches the present)."""
    first, last = _day(start), _day(end) or _PERIOD[1]
    if first is None:
        return None
    return _PERIOD[0] <= first and last <= _PERIOD[1]


def _event_dates(resource: dict[str, Any], period_key: str, instant_key: str) -> tuple[str | None, str | None]:
    """Start and end of an event: its period, or its instant on both sides."""
    period = resource.get(period_key)
    if isinstance(period, dict):
        return period.get("start"), period.get("end")
    instant = resource.get(instant_key)
    return (instant, instant) if isinstance(instant, str) else (None, None)


def _codings(resources: list[dict[str, Any]], path: str) -> list[dict[str, Any]]:
    """Every coding under a CodeableConcept or a list of them (``"type"``, ``"code"``)."""
    out: list[dict[str, Any]] = []
    for resource in resources:
        concept = resource.get(path)
        for item in concept if isinstance(concept, list) else [concept]:
            if isinstance(item, dict):
                out.extend(c for c in item.get("coding", []) if isinstance(c, dict))
    return out


# --- the two measures --------------------------------------------------------------------------


def _finished_in_period(resources: list[dict[str, Any]], period_key: str = "period", instant_key: str = "") -> list[dict[str, Any]]:
    """Resources with ``status = finished`` whose event lies in the period."""
    out = []
    for resource in resources:
        if resource.get("status") != "finished":
            continue
        start, end = _event_dates(resource, period_key, instant_key)
        if _during_period(start, end) is True:
            out.append(resource)
    return out


def cms125(patient: dict[str, Any], owned: list[dict[str, Any]], membership: Membership) -> dict[str, Any]:
    in_period = _finished_in_period([r for r in owned if r.get("resourceType") == "Encounter"])
    qualifying = False if not in_period else membership.any(_codings(in_period, "type"), "CMS125", "qualifying_encounter")
    birth = _day(patient.get("birthDate"))
    age = age_in_years(birth, _PERIOD[1]) if birth else None
    sex_ok = qicore_sex(patient) == FEMALE
    ip = and3(None if age is None else 42 <= age <= 74, sex_ok, qualifying)
    mammograms = []
    for observation in owned:
        if observation.get("resourceType") == "Observation":
            start, end = _event_dates(observation, "effectivePeriod", "effectiveDateTime")
            ended = _day(end)
            if ended is not None and _MAMMOGRAPHY_FIRST_DAY <= ended <= _PERIOD[1]:
                mammograms.append(observation)
    mammography = False if not mammograms else membership.any(_codings(mammograms, "code"), "CMS125", "mammography")
    return {
        "age_at_period_end": age,
        "age_in_42_74": None if age is None else 42 <= age <= 74,
        "qicore_sex_is_female": sex_ok,
        "gender_female": patient.get("gender") == "female",
        "encounters_in_period": len(in_period),
        "qualifying_encounter": qualifying,
        "mammography_in_window": mammography,
        "initial_population": ip,
        "denominator": ip,
        "numerator": and3(ip, mammography),
        "denominator_exclusions": None,
    }


def cms50(owned: list[dict[str, Any]], membership: Membership) -> dict[str, Any]:
    has_encounter = False
    encounters = _finished_in_period([r for r in owned if r.get("resourceType") == "Encounter"])
    if encounters:
        has_encounter = membership.any(_codings(encounters, "type"), "CMS50", "encounter")
    # A procedure counts when it is performed; Synthea writes no status on Procedure.
    procedures = [p for p in owned if p.get("resourceType") == "Procedure" and _during_period(*_event_dates(p, "performedPeriod", "performedDateTime")) is True]
    codings = _codings(procedures, "code")
    literal = any(c.get("system") == _CPT and c.get("code") in _CMS50_LITERAL_CPT for c in codings)
    intervention: bool | None = True if literal else (False if not procedures else membership.any(codings, "CMS50", "intervention"))
    requests = []
    for request in owned:
        if request.get("resourceType") != "ServiceRequest" or request.get("status") not in ("active", "completed") or request.get("intent") != "order":
            continue
        authored = _day(request.get("authoredOn"))
        if authored is not None and _PERIOD[0] <= authored <= _REFERRAL_LAST_DAY:
            requests.append(request)
    referral = False if not requests else membership.any(_codings(requests, "code"), "CMS50", "referral")
    tasks = _finished_in_period([r for r in owned if r.get("resourceType") == "Task"])
    # Closing the loop needs the report to answer the FIRST referral and to end after
    # its authorship; with no referral there is nothing to close. With a referral and a
    # report the pairing is not derived here: unknown, never assumed.
    report = and3(referral, None if tasks else False)
    ip = and3(or3(has_encounter, intervention), referral)
    return {
        "has_encounter_in_period": has_encounter,
        "has_intervention_in_period": intervention,
        "first_referral_in_first_10_months": referral,
        "report_closing_referral": report,
        "initial_population": ip,
        "denominator": ip,
        "numerator": and3(ip, report),
        "denominator_exclusions": None,
    }


def populations(resources: list[dict[str, Any]], scope: list[str], expansions: dict[str, frozenset[tuple[str, str]] | None]) -> dict[str, Any]:
    """Per-patient facts and population counts for both measures, with the rules."""
    membership = Membership(expansions)
    by_patient: dict[str, list[dict[str, Any]]] = {pid: [] for pid in scope}
    patients: dict[str, dict[str, Any]] = {}
    for resource in resources:
        if resource.get("resourceType") == "Patient" and resource.get("id") in by_patient:
            patients[str(resource["id"])] = resource
        else:
            owner = patient_id_of(resource)
            if owner in by_patient:
                by_patient[owner].append(resource)
    out: dict[str, Any] = {"measurement_period": PERIOD, "value_sets": {m: {c: list(o) for c, o in g.items()} for m, g in VALUESETS.items()}}
    for measure in MEASURE_IDS:
        rows = []
        for pid in sorted(scope):
            if measure == "CMS125":
                facts = cms125(patients[pid], by_patient[pid], membership)
            else:
                facts = cms50(by_patient[pid], membership)
            rows.append({"patient_id": pid, **facts})
        counts, unknown = {}, []
        for name in POPULATIONS:
            values = [row[name] for row in rows]
            if any(v is None for v in values):
                counts[name] = None
                unknown.append({"population": name, "patients": [r["patient_id"] for r, v in zip(rows, values, strict=True) if v is None]})
            else:
                counts[name] = sum(1 for v in values if v)
        out[measure] = {
            "library": {"CMS125": "CMS125FHIRBreastCancerScreening", "CMS50": "CMS50FHIRCRLReceiptofSpecialistReport"}[measure],
            "rule": {
                "CMS125": "IP = AgeInYearsAt(2026-12-31) in [42,74] and QI-Core Patient.sex (the us-core-sex extension) = '248152002' and exists a finished Encounter in the period whose type is in Qualifying Encounters (AdultOutpatientEncounters 4.19.000); Denominator = IP; Numerator = IP and a Mammography observation ended in [2024-10-01, 2026-12-31]",
                "CMS50": "IP = (finished Encounter in the period with a type in the six office/ophthalmology/preventive value sets, or a performed Procedure in the period with a Behavioral/Neuropsych Assessment, Psych Visit Diagnostic Evaluation or literal CPT code) and a ServiceRequest in Referral, active/completed, intent order, authoredOn in [2026-01-01, 2026-10-31]; Denominator = IP; Numerator = IP and a completed Task in Consultant Report closing that referral",
            }[measure],
            "not_derived": [
                {"population": "denominator_exclusions", "reason": "CMS125 exclusions need the Hospice, PalliativeCare and AdvancedIllnessandFrailty libraries and their value sets; CMS50 declares none. Not derived here: null, not zero."},
            ],
            "per_patient": rows,
            "counts": counts,
            "unknown": unknown,
        }
    return out


# --- facts, detections ------------------------------------------------------------------------


def _contained_service_requests(node: Any) -> list[dict[str, Any]]:
    """ServiceRequests nested anywhere inside a resource (contained resources may themselves contain)."""
    found: list[dict[str, Any]] = []
    if isinstance(node, dict):
        for item in node.get("contained") or []:
            if isinstance(item, dict):
                if item.get("resourceType") == "ServiceRequest":
                    found.append(item)
                found.extend(_contained_service_requests(item))
    elif isinstance(node, list):
        for item in node:
            found.extend(_contained_service_requests(item))
    return found


def facts(csv_rows: dict[str, list[list[str]]], resources: list[dict[str, Any]], scope: list[str]) -> dict[str, Any]:
    """Counts and shapes of the tier a quality rule can be checked against."""
    table = csv_patients(csv_rows)
    owned = [r for r in resources if patient_id_of(r) is not None or r.get("resourceType") == "Patient"]
    observations = [r for r in resources if r.get("resourceType") == "Observation"]
    quantities = [o["valueQuantity"] for o in observations if isinstance(o.get("valueQuantity"), dict)]
    encounters = [r for r in resources if r.get("resourceType") == "Encounter"]
    contained = [c for r in resources for c in _contained_service_requests(r)]
    return {
        "patients": len(scope),
        "patients_with_us_core_sex_extension": sum(1 for r in resources if r.get("resourceType") == "Patient" and qicore_sex(r) is not None),
        "patients_with_us_core_birthsex_extension": sum(1 for r in resources if r.get("resourceType") == "Patient" and any(isinstance(e, dict) and e.get("url") == US_CORE_BIRTHSEX for e in r.get("extension") or [])),
        "gender_female": sum(1 for r in resources if r.get("resourceType") == "Patient" and r.get("gender") == "female"),
        "top_level_service_requests": sum(1 for r in resources if r.get("resourceType") == "ServiceRequest"),
        "contained_service_requests": len(contained),
        "contained_service_requests_with_code_and_authored_on": sum(1 for c in contained if c.get("code") and c.get("authoredOn")),
        "csv_rows_per_file": {name: len(rows) - 1 for name, rows in sorted(csv_rows.items())},
        "resources": len(resources),
        "resources_by_type": counts_by_type(resources),
        "patient_owned_resources": len(owned),
        "observations_with_status": sum(1 for o in observations if isinstance(o.get("status"), str)),
        "observations_with_quantity": len(quantities),
        "quantities_with_unit": sum(1 for q in quantities if isinstance(q.get("unit"), str) and bool(q["unit"])),
        "encounters_with_period_start": sum(1 for e in encounters if isinstance((e.get("period") or {}).get("start"), str)),
        "encounters_period_in_order": sum(1 for e in encounters if isinstance((e.get("period") or {}).get("start"), str) and isinstance((e.get("period") or {}).get("end"), str) and e["period"]["end"] >= e["period"]["start"]),
        "distinct_resource_ids": len({(r.get("resourceType"), r.get("id")) for r in resources}),
        "birth_dates": {pid: table[pid]["BIRTHDATE"] for pid in sorted(scope)},
        "genders_csv": {pid: table[pid]["GENDER"] for pid in sorted(scope)},
    }


# --- negative controls: what a patient's own clean resources already show (PR136-R06) --------------------
# A negative control ("this rule must not fire for this patient") is asserted only when the patient's clean
# resources carry no natural instance of the issue. Each predicate counts those instances; it reads the source
# only, never a detector's answer.


def _has_text(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def observation_without_status(owned: list[dict[str, Any]]) -> int:
    return sum(1 for r in owned if r.get("resourceType") == "Observation" and not _has_text(r.get("status")))


def encounter_period_reversed(owned: list[dict[str, Any]]) -> int:
    return sum(1 for r in owned if r.get("resourceType") == "Encounter" and isinstance((r.get("period") or {}).get("start"), str) and isinstance((r.get("period") or {}).get("end"), str) and r["period"]["end"] < r["period"]["start"])


def _quantities(owned: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [r["valueQuantity"] for r in owned if r.get("resourceType") == "Observation" and isinstance(r.get("valueQuantity"), dict)]


def quantity_without_display_unit(owned: list[dict[str, Any]]) -> int:
    return sum(1 for q in _quantities(owned) if not _has_text(q.get("unit")))


def quantity_without_usable_unit(owned: list[dict[str, Any]]) -> int:
    return sum(1 for q in _quantities(owned) if not _has_text(q.get("unit")) and not _has_text(q.get("code")))


#: element names whose object is a CodeableConcept in the resources Synthea writes
_CONCEPT_KEYS = ("code", "class", "type", "category", "reasonCode", "outcomeCode", "valueCodeableConcept")


def _concepts(node: Any) -> list[dict[str, Any]]:
    """Every CodeableConcept-shaped object of ``node``: the value of a concept element, or any object
    that carries ``coding`` or ``text``."""
    found: list[dict[str, Any]] = []
    if isinstance(node, dict):
        for key, value in node.items():
            if key in _CONCEPT_KEYS and isinstance(value, dict):
                found.append(value)
            found += _concepts(value)
        if "coding" in node or "text" in node:
            found.append(node)
    elif isinstance(node, list):
        for item in node:
            found += _concepts(item)
    return list({id(concept): concept for concept in found}.values())  # each concept once


def codeable_concept_without_coding(owned: list[dict[str, Any]]) -> int:
    return sum(1 for c in _concepts(owned) if not any(isinstance(x, dict) and x.get("code") for x in (c.get("coding") or [])))


def patient_lacks_resource_type(owned: list[dict[str, Any]], resource_type: str = "AllergyIntolerance") -> int:
    """1 when the patient's clean resources hold no ``resource_type`` at all: the detector would fire naturally."""
    return int(not any(r.get("resourceType") == resource_type for r in owned))


SOURCE_PREDICATES: dict[str, Any] = {
    "observation_without_status": observation_without_status,
    "encounter_period_reversed": encounter_period_reversed,
    "quantity_without_display_unit": quantity_without_display_unit,
    "quantity_without_usable_unit": quantity_without_usable_unit,
    "codeable_concept_without_coding": codeable_concept_without_coding,
    "patient_lacks_resource_type": patient_lacks_resource_type,
}
#: how a gold file derived its negative controls: ``seed-complement`` (every patient a seeded defect did not
#: target was a negative; gold files before 2026-12-24) or ``source-predicate`` (this module's default)
NEGATIVE_CONTROL_MODELS = ("seed-complement", "source-predicate")
NEGATIVE_CONTROL_MODEL = "source-predicate"


def detections(defects: list[dict[str, Any]], log: list[dict[str, Any]], resources: list[dict[str, Any]], scope: list[str], model: str = NEGATIVE_CONTROL_MODEL) -> dict[str, Any]:
    """Which rule must fire where, and where no rule may fire (negative controls).

    Under ``source-predicate`` a negative control is asserted ("not detected") only when the patient's own
    clean resources show no natural instance of the rule's issue; otherwise it is ``unknown``, with the count.
    ``seed-complement`` is the earlier rule, kept to re-derive gold files that state it (PR136-R06).
    """
    if model not in NEGATIVE_CONTROL_MODELS:
        raise ValueError(f"unknown negative-control model {model!r}; known: {NEGATIVE_CONTROL_MODELS}")
    owner_of = {str(r.get("id")): patient_id_of(r) for r in resources}
    for record in log:  # an added resource has no owner in the clean set
        for change in record["changes"]:
            if change["after"] is not None:
                owner_of.setdefault(str(change["after"]["resource"]["id"]), patient_id_of(change["after"]["resource"]))
    expected = []
    targeted: dict[str, set[str]] = {}
    for record in log:
        owners = sorted({str(owner_of.get(rid)) for rid in record["resource_ids"]} - {"None"})
        targeted.setdefault(record["rule"], set()).update(owners)
        expected.append(
            {
                "defect_id": record["defect_id"],
                "rule": record["rule"],
                "resource_ids": record["resource_ids"],
                "patients": owners,
                "expected": "detected",
            }
        )
    controls = []
    predicate_of = {d["rule"]: (d.get("source_predicate"), d.get("source_predicate_reason")) for d in defects}
    for rule in sorted(targeted):
        name, why_not = predicate_of.get(rule, (None, "the defect names no source predicate"))
        for pid in sorted(set(scope) - targeted[rule]):
            if model == "seed-complement":
                controls.append({"rule": rule, "patient_id": pid, "expected": "not detected"})
                continue
            owned = [r for r in resources if patient_id_of(r) == pid]
            predicate = SOURCE_PREDICATES.get(name) if name else None
            if predicate is None:
                controls.append({"rule": rule, "patient_id": pid, "expected": "unknown", "reason": why_not or f"no source predicate is defined for {name!r}"})
                continue
            natural = predicate(owned)
            if natural:
                controls.append({"rule": rule, "patient_id": pid, "expected": "unknown", "reason": f"the patient's clean resources already show {natural} natural instance(s): the rule may fire without any seeded defect", "natural_occurrences": natural, "source_predicate": name})
            else:
                controls.append({"rule": rule, "patient_id": pid, "expected": "not detected", "source_predicate": name, "basis": f"the patient's clean resources show no natural instance (source predicate {name})"})
    if model == "seed-complement":
        return {"expected_detections": expected, "negative_controls": controls}  # the shape of a gold file written before the model was named
    if model == "seed-complement":
        return {"expected_detections": expected, "negative_controls": controls}  # the shape of a gold file written before the model was named
    if model == "seed-complement":
        return {"expected_detections": expected, "negative_controls": controls}  # the shape of a gold file written before the model was named
    return {"expected_detections": expected, "negative_controls": controls, "negative_control_model": model}


def derive(csv_rows: dict[str, list[list[str]]], resources: list[dict[str, Any]], scope: list[str], expansions: dict[str, frozenset[tuple[str, str]] | None], detections_in: dict[str, Any] | None = None) -> dict[str, Any]:
    """The gold document of one tier (or of one of its variants)."""
    gold: dict[str, Any] = {
        "format_version": 1,
        "derivation": "rt_a.gold over the SOURCE files only (raw CSV and the generator's FHIR); never DQM or converter output",
        "facts": facts(csv_rows, resources, scope),
        "populations": populations(resources, scope, expansions),
    }
    if detections_in is not None:
        gold["defects"] = detections_in
    return gold


def differences(expected: Any, actual: Any, path: str = "") -> list[str]:
    """Dotted paths at which two gold documents disagree (a planted error must show by name)."""
    here = path or "<root>"
    if isinstance(expected, dict) and isinstance(actual, dict):
        found: list[str] = []
        for key in sorted(set(expected) | set(actual)):
            child = f"{path}.{key}" if path else key
            if key not in expected or key not in actual:
                found.append(child)
            else:
                found.extend(differences(expected[key], actual[key], child))
        return found
    if isinstance(expected, list) and isinstance(actual, list) and len(expected) == len(actual):
        return [d for index, (a, b) in enumerate(zip(expected, actual, strict=True)) for d in differences(a, b, f"{path}[{index}]")]
    return [] if reconcile.canonical_json(expected) == reconcile.canonical_json(actual) else [here]
