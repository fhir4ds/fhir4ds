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
from collections.abc import Sequence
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
    # CMS69 BMI screening and follow-up (us-core-2025 suite), CMS69FHIRPCSBMIScreenAndFollowUp.cql lines 27-37
    "CMS69": {
        "qualifying_encounter": ("2.16.840.1.113883.3.600.1.1751",),  # Encounter to Evaluate BMI
        "followup_high": ("2.16.840.1.113883.3.600.1.1525",),  # Follow Up for Above Normal BMI
        "referral_weight": ("2.16.840.1.113883.3.600.1.1527",),  # Referrals Where Weight Assessment May Occur
        "meds_high": ("2.16.840.1.113883.3.526.3.1561",),  # Medications for Above Normal BMI
        "overweight": ("2.16.840.1.113762.1.4.1047.502",),  # Overweight or Obese
        "followup_low": ("2.16.840.1.113883.3.600.1.1528",),  # Follow Up for Below Normal BMI
        "meds_low": ("2.16.840.1.113883.3.526.3.1562",),  # Medications for Below Normal BMI
        "underweight": ("2.16.840.1.113883.3.526.3.1563",),  # Underweight
        "pregnancy": ("2.16.840.1.113883.3.600.1.1623",),  # Pregnancy or Other Related Diagnoses
    },
    # CMS130 colorectal cancer screening, CMS130FHIRColorectalCancerScrn.cql lines 23-29
    "CMS130": {
        "qualifying_encounter": (
            "2.16.840.1.113883.3.464.1003.101.12.1001",  # Office Visit
            "2.16.840.1.113883.3.526.3.1240",  # Annual Wellness Visit
            "2.16.840.1.113883.3.464.1003.101.12.1025",  # Preventive Care Services Established Office Visit, 18 and Up
            "2.16.840.1.113883.3.464.1003.101.12.1023",  # Preventive Care Services Initial Office Visit, 18 and Up
            "2.16.840.1.113883.3.464.1003.101.12.1016",  # Home Healthcare Services
            "2.16.840.1.113883.3.464.1003.101.12.1089",  # Virtual Encounter
            "2.16.840.1.113883.3.464.1003.101.12.1080",  # Telephone Visits
        ),
        "colonoscopy": ("2.16.840.1.113883.3.464.1003.108.12.1020",),
        "flexible_sigmoidoscopy": ("2.16.840.1.113883.3.464.1003.198.12.1010",),
        "ct_colonography": ("2.16.840.1.113883.3.464.1003.108.12.1038",),
        "fobt": ("2.16.840.1.113883.3.464.1003.198.12.1011",),
        "sdna_fit": ("2.16.840.1.113883.3.464.1003.108.12.1039",),
        "malignant_neoplasm": ("2.16.840.1.113883.3.464.1003.108.12.1001",),
        "total_colectomy": ("2.16.840.1.113883.3.464.1003.198.12.1019",),
    },
    # CMS124 cervical cancer screening, CMS124FHIRCervicalCancerScreen.cql lines 23-32
    "CMS124": {
        "qualifying_encounter": (
            "2.16.840.1.113883.3.464.1003.101.12.1001",  # Office Visit
            "2.16.840.1.113883.3.464.1003.101.12.1025",  # Preventive Care Services Established Office Visit, 18 and Up
            "2.16.840.1.113883.3.464.1003.101.12.1023",  # Preventive Care Services Initial Office Visit, 18 and Up
            "2.16.840.1.113883.3.464.1003.101.12.1016",  # Home Healthcare Services
            "2.16.840.1.113883.3.464.1003.101.12.1080",  # Telephone Visits
            "2.16.840.1.113883.3.464.1003.101.12.1089",  # Virtual Encounter
        ),
        "pap": ("2.16.840.1.113883.3.464.1003.108.12.1017",),
        "hpv": ("2.16.840.1.113883.3.464.1003.110.12.1059",),
        "absence_of_cervix": ("2.16.840.1.113883.3.464.1003.111.12.1016",),
        "hysterectomy": ("2.16.840.1.113883.3.464.1003.198.12.1014",),
    },
}
MEASURE_IDS = ("CMS125", "CMS50", "CMS69", "CMS130", "CMS124")
# The value-set expansions the checkout carries (ordinary committed trees), relative to the repository root:
# the qi-core 2025 suite for CMS125/CMS50 and the us-core 2025 suite for CMS69/CMS130/CMS124.
VALUESET_DIRS = (
    Path("tests/data/ecqm-content-qicore-2025/input/vocabulary/valueset/external"),
    Path("tests/data/dqm-content-cms-2025/input/vocabulary/valueset/external"),
)
VALUESET_DIR = VALUESET_DIRS[0]
# Where each measure's own files live in the checkout (relative to the repository root): the library, the
# Measure resource and the value-set expansions. One entry per measure; the manifest and the runner read it.
# Where an included library is looked up for a suite, in order: the same directories the DQM conformance
# harness passes as include paths (fhir4ds/dqm/tests/conformance/cli.py, "supplemental_cql"), restated as data.
# The us-core content references three shared libraries it does not ship; the repository vendors them
# (tests/data/cql/dqm-content-cms-2025/README.md) and takes FHIRHelpers from the qi-core content.
SUPPLEMENTAL_CQL = Path("tests/data/cql/dqm-content-cms-2025")
SUITES = {
    "qi-core-2025": {
        "cql": Path("tests/data/ecqm-content-qicore-2025/input/cql"),
        "measure": Path("tests/data/ecqm-content-qicore-2025/input/resources/measure"),
        "valuesets": VALUESET_DIRS[0],
        "include_paths": (Path("tests/data/ecqm-content-qicore-2025/input/cql"),),
    },
    "us-core-2025": {
        "cql": Path("tests/data/dqm-content-cms-2025/input/cql"),
        "measure": Path("tests/data/dqm-content-cms-2025/input/resources/measure"),
        "valuesets": VALUESET_DIRS[1],
        "include_paths": (
            Path("tests/data/dqm-content-cms-2025/input/cql"),
            Path("tests/data/ecqm-content-qicore-2025/input/cql"),
            SUPPLEMENTAL_CQL,
        ),
    },
}
MEASURE_SUITE = {"CMS125": "qi-core-2025", "CMS50": "qi-core-2025", "CMS69": "us-core-2025", "CMS130": "us-core-2025", "CMS124": "us-core-2025"}
# The order the runner evaluates suites in, each suite's measures consecutively. Measured 2026-12-24: after a
# qi-core measure has been translated in a process, a us-core one fails with
# "Included library 'hl7.fhir.uv.cql.FHIRHelpers' (alias 'FHIRHelpers') could not be loaded" (both suites ship a
# FHIRHelpers.cql in their own directory; the us-core one is included under its qualified name); the reverse order
# translates every measure. A product-side include-resolution observation, reported on AMUX-334, not patched here.
SUITE_EVALUATION_ORDER = ("us-core-2025", "qi-core-2025")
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
    """The expansions from the checkout's own value-set directories (unknown where neither carries one)."""
    return load_valuesets([repo_root / d for d in VALUESET_DIRS if (repo_root / d).is_dir()] or None)


def valueset_status(expansions: dict[str, frozenset[tuple[str, str]] | None]) -> dict[str, Any]:
    known = sum(1 for v in expansions.values() if v is not None)
    return {
        "directories": [d.as_posix() for d in VALUESET_DIRS] if known else None,
        **({} if known else {"directories_reason": "the checkout carries no expansions"}),
        "known": known,
        "unknown": sorted(o for o, v in expansions.items() if v is None),
    }


def load_valuesets(directory: Path | Sequence[Path] | None) -> dict[str, frozenset[tuple[str, str]] | None]:
    """``oid -> {(system, code)}`` for every value set above, or ``None`` where no directory carries it.

    A directory is searched for a file whose name contains the oid (``valueset-<oid>.json`` in the
    qi-core suite, ``ValueSet-<oid>-<version>.json`` in the us-core suite).
    """
    directories = [directory] if isinstance(directory, Path) else list(directory or [])
    out: dict[str, frozenset[tuple[str, str]] | None] = {}
    for groups in VALUESETS.values():
        for oids in groups.values():
            for oid in oids:
                found = valueset_file(oid, directories)
                pairs = None if found is None else expansion_pairs(found)
                out[oid] = None if pairs is None else frozenset((system, code) for system, code, *_ in pairs)
    return out


def valueset_file(oid: str, directories: Sequence[Path]) -> Path | None:
    """The expansion file of a value set: the first directory (in order) holding a file whose name contains the oid.

    ``valueset-<oid>.json`` in the qi-core suite, ``ValueSet-<oid>-<version>.json`` in the us-core suite.
    ``None`` when no directory carries it. The one lookup the loader, the manifest and the binding share.
    """
    for root in directories:
        found = sorted(Path(root).glob(f"*{oid}*.json"))
        if found:
            return found[0]
    return None


def measure_sources(repo_root: Path) -> dict[str, dict[str, Path]]:
    """Per measure: its library file, Measure resource, value-set directory and include paths of its suite."""
    out: dict[str, dict[str, Path]] = {}
    for measure in MEASURE_IDS:
        suite = SUITES[MEASURE_SUITE[measure]]
        name = MEASURES[measure]["library"]
        out[measure] = {
            "library": repo_root / suite["cql"] / f"{name}.cql",
            "measure": repo_root / suite["measure"] / f"{name}.json",
            "valuesets": repo_root / suite["valuesets"],
            "cql_dir": repo_root / suite["cql"],
            "include_paths": [repo_root / path for path in suite["include_paths"]],
        }
    return out


def load_library_file(name: str, include_paths: Sequence[Path]) -> Path | None:
    """The file the public ``evaluate_measure`` loader reads for an include: ``<name>.cql``, then the short
    name after the last dot, in the first include path that has either."""
    for directory in include_paths:
        for candidate in (Path(directory) / f"{name}.cql", Path(directory) / f"{name.rsplit('.', 1)[-1]}.cql"):
            if candidate.is_file():
                return candidate
    return None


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
        return self.one(codings, measure, criterion) if codings else False

    def one(self, codings: list[dict[str, Any]], measure: str, criterion: str) -> bool | None:
        """Whether ONE resource's codings are in the criterion's value sets (unknown when an expansion is missing)."""
        oids = VALUESETS[measure][criterion]
        known = [self._expansions[oid] for oid in oids]
        if any(k is None for k in known):
            return None
        pairs = {(c.get("system"), c.get("code")) for c in codings}
        return any(pair in expansion for expansion in known if expansion for pair in pairs)

    def expansion(self, oid: str) -> frozenset[tuple[str, str]] | None:
        return self._expansions.get(oid)

    def known(self, measure: str, criterion: str) -> bool:
        return all(self._expansions[oid] is not None for oid in VALUESETS[measure][criterion])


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
        # each population flag is the truth of that population's OWN definition (CMS125FHIR…:33-56, 99-102)
        "initial_population": ip,
        "denominator": ip,  # define "Denominator": "Initial Population"
        "numerator": mammography,
        "denominator_exclusions": None,
    }


def cms50(owned: list[dict[str, Any]], membership: Membership) -> dict[str, Any]:
    """CMS50 Receipt of Specialist Report (CMS50FHIRCRLReceiptofSpecialistReport.cql:33-134, 135-137)."""
    has_encounter = False
    encounters = _finished_in_period(_typed(owned, "Encounter"))
    if encounters:
        has_encounter = membership.any(_codings(encounters, "type"), "CMS50", "encounter")
    # Has Intervention during Measurement Period (99-109): procedures performed in the period. Synthea writes no
    # status on Procedure, so a procedure without one is read as performed (the fixture cases all carry `completed`).
    procedures = [p for p in _typed(owned, "Procedure") if p.get("status") in (None, "completed") and _during_period(*_event_dates(p, "performedPeriod", "performedDateTime")) is True]
    codings = _codings(procedures, "code")
    literal = any(c.get("system") == _CPT and c.get("code") in _CMS50_LITERAL_CPT for c in codings)
    intervention: bool | None = True if literal else (False if not procedures else membership.any(codings, "CMS50", "intervention"))
    # First Referral during First 10 Months of Measurement Period (111-121): the earliest by authoredOn of the
    # ServiceRequests in "Referral", active or completed, intent order, authoredOn in [start, Oct 31]
    referrals: list[dict[str, Any]] = []
    for request in _typed(owned, "ServiceRequest"):
        if request.get("status") not in ("active", "completed") or request.get("intent") != "order":
            continue
        authored = _day(request.get("authoredOn"))
        if authored is None or not _PERIOD[0] <= authored <= _REFERRAL_LAST_DAY:
            continue
        inside = membership.one(_codings([request], "code"), "CMS50", "referral")
        if inside is None:
            referrals.append({"request": request, "day": authored, "unknown": True})
        elif inside:
            referrals.append({"request": request, "day": authored, "unknown": False})
    unknown_referral = any(r["unknown"] for r in referrals)
    known = [r for r in referrals if not r["unknown"]]
    referral = None if (unknown_referral and not known) else bool(known)
    first = min(known, key=lambda r: (r["day"], str(r["request"].get("id")))) if known else None
    # Referring Clinician Receives Consultant Report to Close Referral Loop (126-133): a Task in
    # "Consultant Report", status completed, whose basedOn names the FIRST referral (TaskGetRequestID, 135-137),
    # whose executionPeriod ends after that referral's authoredOn and during the measurement period
    report: bool | None = False if first is None else None
    first_id = str(first["request"].get("id")) if first else None
    report_known = False
    if first is not None:
        report = False
        for task in _typed(owned, "Task"):
            if task.get("status") != "completed":
                continue
            based_on = [str((b or {}).get("reference", "")).split("/")[-1] for b in task.get("basedOn") or [] if isinstance(b, dict)]
            if first_id not in based_on:
                continue
            ended = _day(_event_dates(task, "executionPeriod", "")[1])
            if ended is None or not _PERIOD[0] <= ended <= _PERIOD[1]:
                continue
            inside = membership.one(_codings([task], "code"), "CMS50", "consultant_report")
            if inside is None:
                report = None if report is False else report
                continue
            if inside and ended > first["day"]:
                report_known = True
        if report_known:
            report = True
    ip = and3(or3(has_encounter, intervention), referral)
    return {
        "has_encounter_in_period": has_encounter,
        "has_intervention_in_period": intervention,
        "first_referral_in_first_10_months": referral,
        "first_referral_id": first_id,
        "report_closing_referral": report,
        # each population flag is the truth of that population's OWN definition (CMS50FHIR…:33-34, 48-52, 123-132)
        "initial_population": ip,
        "denominator": ip,  # define "Denominator": "Initial Population"
        "numerator": report,
        "denominator_exclusions": None,
    }


def populations_inputs(repo_root: Path | None = None) -> dict[str, Any]:
    """What the populations are derived with: the measurement period, per measure the value sets by criterion, and
    the library file each derivation restates (its repository path and sha256 when the checkout has it)."""
    inputs: dict[str, Any] = {"measurement_period": PERIOD, "value_sets": {m: {c: list(o) for c, o in g.items()} for m, g in VALUESETS.items()}}
    if repo_root is not None:
        inputs["libraries"] = {
            measure: {"file": sources["library"].relative_to(repo_root).as_posix() if sources["library"].is_file() else None, "sha256": hashlib.sha256(sources["library"].read_bytes()).hexdigest() if sources["library"].is_file() else None}
            for measure, sources in measure_sources(repo_root).items()
        }
    return inputs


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
    out: dict[str, Any] = {}  # measure id -> its block; the derivation inputs are written by ``derive``
    for measure in MEASURE_IDS:
        definition = MEASURES[measure]
        rows = []
        for pid in sorted(scope):
            facts = definition["derive"](patients[pid], by_patient[pid], membership)
            rows.append({"patient_id": pid, **facts})
        counts, unknown = {}, []
        for name in POPULATIONS:
            values = [row[name] for row in rows]
            if any(v is None for v in values):
                counts[name] = None
                unknown.append({"population": name, "patients": [r["patient_id"] for r, v in zip(rows, values, strict=True) if v is None]})
            else:
                counts[name] = sum(1 for v in values if v)
        attributed = attribute(rows, unknown)
        out[measure] = {
            "library": definition["library"],
            "rule": definition["rule"],
            "not_derived": definition["not_derived"],
            "per_patient": rows,
            "counts": counts,
            "unknown": unknown,
            **attributed,
        }
    return out


#: the rule the attribution layer applies, the one `MeasureEvaluator._population_masks` applies when a measure is
#: scored (fhir4ds/dqm/evaluator.py; the repository note "DQM Population Attribution" in AGENTS.md)
ATTRIBUTION_RULE = (
    "FHIR CQM attribution as MeasureEvaluator._population_masks applies it when a measure is scored: "
    "denominator = initial population AND denominator flag; denominator_exclusion = denominator AND exclusions; "
    "denominator_after_exclusion = denominator AND NOT exclusions; numerator = denominator_after_exclusion AND numerator flag; "
    "denominator_exception = denominator_after_exclusion AND NOT numerator AND exceptions; "
    "denominator_final = denominator_after_exclusion AND NOT exceptions. A population whose flag is unknown for "
    "any patient makes the counts that read it null, with the reason."
)


def _count(flags: list[bool | None]) -> int | None:
    return None if any(f is None for f in flags) else sum(1 for f in flags if f)


def _and(*masks: list[bool | None]) -> list[bool | None]:
    """Element-wise CQL three-valued conjunction over equally long masks."""
    return [and3(*cells) for cells in zip(*masks, strict=True)]


def _not(mask: list[bool | None]) -> list[bool | None]:
    return [None if f is None else not f for f in mask]


def _unknown_reason(population: str, unknown: list[dict[str, Any]]) -> str | None:
    for item in unknown:
        if item["population"] == population:
            return f"the {population} flag is unknown for {len(item['patients'])} patient(s)"
    return None


def attribute(rows: list[dict[str, Any]], unknown: list[dict[str, Any]]) -> dict[str, Any]:
    """What a MeasureReport would count, from the per-patient population flags. Never blended into them.

    The flags are each population's own definition; a numerator definition can be true for a patient outside
    the initial population. Attribution, applied at scoring, drops such a patient. Where the two layers differ
    the patients are listed with the reason.
    """
    flag = {name: [row[name] for row in rows] for name in POPULATIONS}
    denominator = _and(flag["initial_population"], flag["denominator"])
    exclusion = _and(denominator, flag["denominator_exclusions"])
    after_exclusion = _and(denominator, _not(exclusion))
    numerator = _and(after_exclusion, flag["numerator"])
    reasons = {name: _unknown_reason(name, unknown) for name in POPULATIONS}
    counts = {
        "initial_population": _count(flag["initial_population"]),
        "denominator": _count(denominator),
        "denominator_exclusion": _count(exclusion),
        "denominator_after_exclusion": _count(after_exclusion),
        "numerator": _count(numerator),
    }
    count_reasons = {name: reason for name, reason in (("denominator", reasons["initial_population"] or reasons["denominator"]), ("denominator_exclusion", reasons["denominator_exclusions"]), ("denominator_after_exclusion", reasons["denominator_exclusions"]), ("numerator", reasons["denominator_exclusions"] or reasons["numerator"])) if reason}
    differences = []
    # a difference is a flag that is TRUE and a count that is certainly not; an unknown count is not a difference
    for patient, definition_flag, attributed_flag in zip(rows, flag["numerator"], numerator, strict=True):
        if definition_flag is True and attributed_flag is False:
            differences.append({"patient_id": patient["patient_id"], "population": "numerator", "flag": True, "attributed": False, "reason": "Numerator definition true outside the initial population" if patient["initial_population"] is not True else "Numerator definition true for a patient the denominator exclusion removes"})
    for patient, definition_flag, attributed_flag in zip(rows, flag["denominator_exclusions"], exclusion, strict=True):
        if definition_flag is True and attributed_flag is False:
            differences.append({"patient_id": patient["patient_id"], "population": "denominator_exclusions", "flag": True, "attributed": False, "reason": "Denominator Exclusions definition true outside the initial population"})
    masks = {
        "initial_population": flag["initial_population"],
        "denominator": denominator,
        "denominator_exclusion": exclusion,
        "denominator_after_exclusion": after_exclusion,
        "numerator": numerator,
    }
    bounds = {name: {"min": sum(1 for f in mask if f is True), "max": sum(1 for f in mask if f is not False)} for name, mask in masks.items()}
    return {
        "attribution_rule": ATTRIBUTION_RULE,
        "attributed_counts": counts,
        "attributed_count_reasons": count_reasons,
        # where an unknown flag (an exclusion that is not derived) keeps a count open: the least and the most it
        # could be. A numerator's upper bound never contains a patient outside the initial population.
        "attributed_bounds": bounds,
        "denominator_exception": {"count": None, "reason": "denominator exceptions are not derived for this measure"},
        "denominator_final": {"count": None, "reason": "denominator exceptions are not derived, so the final denominator cannot remove them"},
        "attribution_differences": differences,
    }


FINAL_STATUSES = ("final", "amended", "corrected")
_PERFORMED = ("procedure", "performed")
_BMI_PROFILE = "StructureDefinition/us-core-bmi"
_PREGNANCY_PROFILE = "StructureDefinition/us-core-observation-pregnancystatus"


def _typed(owned: list[dict[str, Any]], kind: str) -> list[dict[str, Any]]:
    return [r for r in owned if r.get("resourceType") == kind]


def _profiled(resource: dict[str, Any], suffix: str) -> bool:
    return any(isinstance(p, str) and p.endswith(suffix) for p in (resource.get("meta") or {}).get("profile", []))


def _status_in(resource: dict[str, Any], statuses: tuple[str, ...]) -> bool:
    return resource.get("status") in statuses


def _has_value(resource: dict[str, Any]) -> bool:
    """CQL ``value is not null``: any ``value[x]`` element is present."""
    return any(k.startswith("value") and k != "valueSet" for k in resource) or "component" in resource


def _category(resource: dict[str, Any], code: str) -> bool:
    return any(c.get("code") == code for cat in resource.get("category") or [] for c in (cat.get("coding") or []) if isinstance(cat, dict))


def _age_at(patient: dict[str, Any], day: dt.date | None) -> int | None:
    birth = _day(patient.get("birthDate"))
    return age_in_years(birth, day) if birth and day else None


def _condition_span(condition: dict[str, Any]) -> tuple[dt.date | None, dt.date | None]:
    """``prevalenceInterval``: onset (or the recorded date) to abatement (open when absent)."""
    onset = _day(condition.get("onsetDateTime"))
    if onset is None and isinstance(condition.get("onsetPeriod"), dict):
        onset = _day(condition["onsetPeriod"].get("start"))
    if onset is None and isinstance(condition.get("onsetAge"), dict):
        onset = None
    end = _day(condition.get("abatementDateTime"))
    if end is None and isinstance(condition.get("abatementPeriod"), dict):
        end = _day(condition["abatementPeriod"].get("end"))
    return onset or _day(condition.get("recordedDate")), end


def _conditions(owned: list[dict[str, Any]], membership: Membership, measure: str, criterion: str) -> list[dict[str, Any]] | None:
    """Conditions whose code is in the value set; ``None`` when the expansion is unknown."""
    found: list[dict[str, Any]] = []
    for condition in _typed(owned, "Condition"):
        inside = membership.one(_codings([condition], "code"), measure, criterion)
        if inside is None:
            return None
        if inside:
            found.append(condition)
    return found


def _condition_started_by(conditions: list[dict[str, Any]] | None, day: dt.date | None) -> bool | None:
    """Whether one of the selected conditions' prevalence starts on or before ``day`` (unknown inputs stay unknown)."""
    if conditions is None:
        return None
    if not conditions:
        return False
    if day is None:
        return False  # a null reference day makes every comparison false (CQL three-valued logic)
    return any(start is not None and start <= day for start, _ in map(_condition_span, conditions))


def _decided(flags: list[bool | None]) -> bool | None:
    """``exists`` over flags: True if any is True, else None if any is unknown, else False."""
    if any(f is True for f in flags):
        return True
    return None if any(f is None for f in flags) else False


def cms69(patient: dict[str, Any], owned: list[dict[str, Any]], membership: Membership) -> dict[str, Any]:
    """CMS69 BMI screening and follow-up (lines 47-196)."""
    conditions = _typed(owned, "Condition")
    encounters = [e for e in _typed(owned, "Encounter") if e.get("status") == "finished" and (e.get("class") or {}).get("code") != "VR" and _during_period(*_event_dates(e, "period", "")) is True]
    qualifying = [(e, membership.one(_codings([e], "type"), "CMS69", "qualifying_encounter")) for e in encounters]
    adult = [_age_at(patient, _day((e.get("period") or {}).get("start"))) for e, inside in qualifying if inside is True]
    ip = None if any(inside is None for _, inside in qualifying) else any(age is not None and age >= 18 for age in adult)
    # BMI During Measurement Period (68-71): the BMI profile, performed, value > 0 kg/m2, effective in the period
    bmis = [o for o in _typed(owned, "Observation") if _profiled(o, _BMI_PROFILE) and _status_in(o, FINAL_STATUSES) and isinstance((o.get("valueQuantity") or {}).get("value"), (int, float)) and o["valueQuantity"]["value"] > 0 and o["valueQuantity"].get("unit", o["valueQuantity"].get("code")) in ("kg/m2",) and _during_period(*_event_dates(o, "effectivePeriod", "effectiveDateTime")) is True]
    values = sorted(float(o["valueQuantity"]["value"]) for o in bmis)
    high, low = any(v >= 25 for v in values), any(v < 18.5 for v in values)
    normal = any(18.5 <= v < 25 for v in values) and not (high or low)
    in_period = lambda day: day is not None and _PERIOD[0] <= day <= _PERIOD[1]  # noqa: E731

    def ordered(kinds: dict[str, str], reason: str, extra_in_period: bool) -> bool | None:
        flags: list[bool | None] = []
        for kind, criterion in kinds.items():
            for resource in _typed(owned, kind):
                # a MedicationRequest carries its medication under medicationCodeableConcept, not code
                coded = "medicationCodeableConcept" if kind == "MedicationRequest" else "code"
                code_in = membership.one(_codings([resource], coded), "CMS69", criterion)
                if code_in is None:
                    flags.append(None)
                    continue
                if not code_in:
                    continue
                authored = _day(resource.get("authoredOn"))
                coded = membership.one(_codings([resource], "reasonCode"), "CMS69", reason)
                preceded = _condition_started_by(_conditions(conditions, membership, "CMS69", reason), authored)
                if extra_in_period and not in_period(authored):
                    preceded = False
                flags.append(or3(coded, preceded))
        return _decided(flags)

    def performed(criterion: str, reason: str, needs_status: bool) -> bool | None:
        flags: list[bool | None] = []
        for procedure in _typed(owned, "Procedure"):
            code_in = membership.one(_codings([procedure], "code"), "CMS69", criterion)
            if code_in is None:
                flags.append(None)
                continue
            if not code_in:
                continue
            start = _day(_event_dates(procedure, "performedPeriod", "performedDateTime")[0])
            coded = membership.one(_codings([procedure], "reasonCode"), "CMS69", reason)
            if needs_status and procedure.get("status") != "completed":
                coded = False
            selected = _conditions(conditions, membership, "CMS69", reason) if start is not None else []
            overlapping = False
            for condition in selected or []:
                first, last = _condition_span(condition)
                if first is not None and first <= start and not (last is not None and last < start):
                    overlapping = True
            flags.append(or3(coded, overlapping if selected is not None else None))
        return _decided(flags)

    high_ordered = ordered({"ServiceRequest": "followup_high", "MedicationRequest": "meds_high"}, "overweight", False)
    high_referrals = ordered({"ServiceRequest": "referral_weight"}, "overweight", False)
    high_done = performed("followup_high", "overweight", False)
    low_ordered = ordered({"ServiceRequest": "followup_low", "MedicationRequest": "meds_low"}, "underweight", True)
    low_referrals = ordered({"ServiceRequest": "referral_weight"}, "underweight", True)
    low_done = performed("followup_low", "underweight", True)
    high_follow = and3(high, or3(high_ordered, high_referrals, high_done))
    low_follow = and3(low, or3(low_ordered, low_referrals, low_done))
    # Is Pregnant During Measurement Period (178-190)
    pregnancy = _conditions(conditions, membership, "CMS69", "pregnancy")
    pregnant_condition = False
    for condition in pregnancy or []:
        first, last = _condition_span(condition)
        if first is not None and first <= _PERIOD[1] and (last is None or last >= _PERIOD[0]):
            pregnant_condition = True
    pregnant_observation = False
    for observation in _typed(owned, "Observation"):
        if _profiled(observation, _PREGNANCY_PROFILE) and _status_in(observation, FINAL_STATUSES) and _during_period(*_event_dates(observation, "effectivePeriod", "effectiveDateTime")) is True and membership.one(_codings([observation], "valueCodeableConcept"), "CMS69", "pregnancy"):
            pregnant_observation = True
    pregnant = or3(None if pregnancy is None else pregnant_condition, pregnant_observation)
    return {
        "qualifying_encounters_in_period": sum(1 for _, inside in qualifying if inside is True),
        "age_at_first_qualifying_encounter": min(adult) if adult else None,
        "bmi_values_in_period": values,
        "bmi_high": high,
        "bmi_low": low,
        "bmi_normal": normal,
        "high_bmi_follow_up": high_follow,
        "low_bmi_follow_up": low_follow,
        "pregnant_during_period": pregnant,
        # each population flag is the truth of that population's OWN definition (CMS69…:47-66); attribution is
        # a separate layer, ``attributed_counts``
        "initial_population": ip,
        "denominator": ip,  # define "Denominator": "Initial Population"
        "numerator": or3(high_follow, low_follow, normal),
        "denominator_exclusions": or3(None, None, pregnant),
    }


def cms130(patient: dict[str, Any], owned: list[dict[str, Any]], membership: Membership) -> dict[str, Any]:
    """CMS130 colorectal cancer screening (lines 48-110)."""
    age = _age_at(patient, _PERIOD[1])
    encounters = _finished_in_period(_typed(owned, "Encounter"))
    qualifying = membership.any(_codings(encounters, "type"), "CMS130", "qualifying_encounter") if encounters else False
    ip = and3(None if age is None else 46 <= age <= 75, qualifying)

    def performed_procedure(criterion: str, years_back: int) -> bool | None:
        flags: list[bool | None] = []
        for procedure in _typed(owned, "Procedure"):
            if procedure.get("status") != "completed":
                continue
            inside = membership.one(_codings([procedure], "code"), "CMS130", criterion)
            if inside is None:
                flags.append(None)
            elif inside:
                ended = _day(_event_dates(procedure, "performedPeriod", "performedDateTime")[1])
                flags.append(ended is not None and dt.date(_PERIOD[1].year - years_back, 1, 1) <= ended <= _PERIOD[1])
        return _decided(flags)

    def lab_or_study(criterion: str, years_back: int, imaging: bool) -> bool | None:
        flags: list[bool | None] = []
        for observation in _typed(owned, "Observation"):
            if not _status_in(observation, FINAL_STATUSES) or (imaging and not _category(observation, "imaging")):
                continue
            inside = membership.one(_codings([observation], "code"), "CMS130", criterion)
            if inside is None:
                flags.append(None)
            elif inside:
                ended = _day(_event_dates(observation, "effectivePeriod", "effectiveDateTime")[1])
                flags.append(ended is not None and dt.date(_PERIOD[1].year - years_back, 1, 1) <= ended <= _PERIOD[1] and (imaging or _has_value(observation)))
        return _decided(flags)

    colonoscopy = performed_procedure("colonoscopy", 9)
    sigmoidoscopy = performed_procedure("flexible_sigmoidoscopy", 4)
    ct_colonography = lab_or_study("ct_colonography", 4, imaging=True)
    fobt = lab_or_study("fobt", 0, imaging=False)
    sdna = lab_or_study("sdna_fit", 2, imaging=False)
    neoplasm = _decided([membership.one(_codings([c], "code"), "CMS130", "malignant_neoplasm") for c in _typed(owned, "Condition")])
    colectomy = performed_procedure("total_colectomy", 200)
    return {
        "age_at_period_end": age,
        "age_in_46_75": None if age is None else 46 <= age <= 75,
        "qualifying_encounter": qualifying,
        "colonoscopy_within_9_years": colonoscopy,
        "flexible_sigmoidoscopy_within_4_years": sigmoidoscopy,
        "ct_colonography_within_4_years": ct_colonography,
        "fobt_in_period": fobt,
        "sdna_fit_within_2_years": sdna,
        "malignant_neoplasm_of_colon": neoplasm,
        "total_colectomy": colectomy,
        # each population flag is the truth of that population's OWN definition (CMS130…:48-70)
        "initial_population": ip,
        "denominator": ip,  # define "Denominator": "Initial Population"
        "numerator": or3(colonoscopy, sigmoidoscopy, ct_colonography, fobt, sdna),
        "denominator_exclusions": None,
    }


def cms124(patient: dict[str, Any], owned: list[dict[str, Any]], membership: Membership) -> dict[str, Any]:
    """CMS124 cervical cancer screening (lines 41-92). ``Patient.sex()`` is the us-core-sex extension."""
    age = _age_at(patient, _PERIOD[1])
    encounters = _finished_in_period(_typed(owned, "Encounter"))
    qualifying = membership.any(_codings(encounters, "type"), "CMS124", "qualifying_encounter") if encounters else False
    sex_ok = qicore_sex(patient) == FEMALE
    ip = and3(None if age is None else 24 <= age <= 64, sex_ok, qualifying)

    def test(criterion: str, years_back: int, minimum_age: int | None) -> bool | None:
        flags: list[bool | None] = []
        for observation in _typed(owned, "Observation"):
            if not _status_in(observation, FINAL_STATUSES):
                continue
            inside = membership.one(_codings([observation], "code"), "CMS124", criterion)
            if inside is None:
                flags.append(None)
            elif inside:
                day = _day(_event_dates(observation, "effectivePeriod", "effectiveDateTime")[1])
                # An unknown age keeps the criterion unknown; it is never a zero (REV-D-004).
                age_at_test = _age_at(patient, day)
                old_enough = minimum_age is None or (None if age_at_test is None else age_at_test >= minimum_age)
                flags.append(day is not None and dt.date(_PERIOD[1].year - years_back, 1, 1) <= day <= _PERIOD[1] and _has_value(observation) and old_enough)
        return _decided(flags)

    pap = test("pap", 2, None)
    hpv = test("hpv", 4, 30)
    return {
        "age_at_period_end": age,
        "age_in_24_64": None if age is None else 24 <= age <= 64,
        "qicore_sex_is_female": sex_ok,
        "gender_female": patient.get("gender") == "female",
        "qualifying_encounter": qualifying,
        "pap_within_3_years": pap,
        "hpv_within_5_years_age_30_plus": hpv,
        # each population flag is the truth of that population's OWN definition (CMS124…:41-68)
        "initial_population": ip,
        "denominator": ip,  # define "Denominator": "Initial Population"
        "numerator": or3(pap, hpv),
        "denominator_exclusions": None,
    }


MEASURES: dict[str, dict[str, Any]] = {
    "CMS125": {
        "library": "CMS125FHIRBreastCancerScreening",
        "rule": "IP = AgeInYearsAt(2026-12-31) in [42,74] and QI-Core Patient.sex (the us-core-sex extension) = '248152002' and exists a finished Encounter in the period whose type is in Qualifying Encounters (AdultOutpatientEncounters 4.19.000); Denominator = IP; Numerator = IP and a Mammography observation ended in [2024-10-01, 2026-12-31]",
        "derive": cms125,
        "not_derived": [{"population": "denominator_exclusions", "reason": "needs the Hospice, PalliativeCare and AdvancedIllnessandFrailty libraries and their value sets; not derived here: null, not zero."}],
    },
    "CMS50": {
        "library": "CMS50FHIRCRLReceiptofSpecialistReport",
        "rule": "IP = (finished Encounter in the period with a type in the six office/ophthalmology/preventive value sets, or a performed Procedure in the period with a Behavioral/Neuropsych Assessment, Psych Visit Diagnostic Evaluation or literal CPT code) and a ServiceRequest in Referral, active/completed, intent order, authoredOn in [2026-01-01, 2026-10-31]; Denominator = IP; Numerator = IP and a completed Task in Consultant Report closing that referral",
        "derive": lambda patient, owned, membership: cms50(owned, membership),
        "not_derived": [{"population": "denominator_exclusions", "reason": "CMS50 declares no denominator exclusion; the field is null because this derivation states nothing about it."}],
    },
    "CMS69": {
        "library": "CMS69FHIRPCSBMIScreenAndFollowUp",
        "rule": "IP = a finished, non-virtual Encounter in the period whose type is in Encounter to Evaluate BMI, at age 18 or more at its start; Denominator = IP; Numerator = BMI (us-core-bmi profile, performed, > 0 kg/m2, in the period) is normal (18.5 to < 25 and no high or low value), or high (>= 25) / low (< 18.5) with a follow-up intervention ordered (ServiceRequest or MedicationRequest in the follow-up, referral or medication value sets, justified by reasonCode or a preceding Overweight/Underweight condition) or performed (Procedure) starting in the period",
        "derive": cms69,
        "not_derived": [{"population": "denominator_exclusions", "reason": "Hospice and PalliativeCare are library calls not derived here; the pregnancy leg IS derived. Null unless pregnancy makes the exclusion true."}, {"population": "denominator_exceptions", "reason": "not derived (medical or patient reason for no BMI or no follow-up); not part of the population counts"}],
    },
    "CMS130": {
        "library": "CMS130FHIRColorectalCancerScrn",
        "rule": "IP = AgeInYearsAt(2026-12-31) in [46,75] and a finished Encounter in the period with a type in Qualifying Encounters (AdultOutpatientEncounters); Denominator = IP; Numerator = a completed colonoscopy ended in [2017-01-01, 2026-12-31], or a flexible sigmoidoscopy (4 years), CT colonography observation with category imaging (4 years), FOBT laboratory observation with a value in the period, or sDNA FIT (2 years)",
        "derive": cms130,
        "not_derived": [{"population": "denominator_exclusions", "reason": "Hospice, AdvancedIllnessandFrailty and PalliativeCare are library calls not derived here; malignant neoplasm and total colectomy ARE derived as facts. Null, not zero."}],
    },
    "CMS124": {
        "library": "CMS124FHIRCervicalCancerScreen",
        "rule": "IP = AgeInYearsAt(2026-12-31) in [24,64] and USCore Patient.sex() (the us-core-sex extension) = '248152002' and a finished Encounter in the period with a type in the six encounter value sets; Denominator = IP; Numerator = a Pap Test observation with a value ended in [2024-01-01, 2026-12-31], or an HPV Test with a value ended in [2022-01-01, 2026-12-31] at age 30 or more",
        "derive": cms124,
        "not_derived": [{"population": "denominator_exclusions", "reason": "Hospice and PalliativeCare are library calls not derived here; absence of the cervix is not derived either. Null, not zero."}],
    },
}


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
    return {"expected_detections": expected, "negative_controls": controls, "negative_control_model": model}


def derive(csv_rows: dict[str, list[list[str]]], resources: list[dict[str, Any]], scope: list[str], expansions: dict[str, frozenset[tuple[str, str]] | None], detections_in: dict[str, Any] | None = None, repo_root: Path | None = None) -> dict[str, Any]:
    """The gold document of one tier (or of one of its variants)."""
    gold: dict[str, Any] = {
        "format_version": 1,
        "derivation": "rt_a.gold over the SOURCE files only (raw CSV and the generator's FHIR); never DQM or converter output",
        "inputs": populations_inputs(repo_root) if repo_root is not None else populations_inputs(),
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
