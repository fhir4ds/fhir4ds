"""Identity for the RT-B reference workflow: crosswalk, seeded duplicates, gold labels.

Pure functions over Patient resources. Nothing here links a patient by
inference: the crosswalk is an equality on a source identifier, and the
matcher's output is only ever SCORED against the labels produced here.
"""

from __future__ import annotations

import copy
import datetime as dt
import json
from typing import Any

from .reconcile import beneficiary_identifiers

# How a seeded duplicate differs from its original. Each is a real way two
# records of one person come to differ; the label is true by construction.
DUPLICATE_KINDS = ("exact_copy", "name_transposition", "dob_off_by_one", "nickname")


CROSSWALK_METHOD = "source identifier equality: claims Patient.identifier == clinical Patient.id"
CROSSWALK_IDENTIFIER_SYSTEM = "untyped identifier (no system): the source beneficiary_id of the claims contract"
# The identity policy the crosswalk is allowed to apply. Anything it does not
# cover is counted as ambiguous and linked to nobody.
CROSSWALK_POLICY = (
    "a claims Patient links only when it carries exactly one beneficiary identifier "
    "and exactly one clinical Patient has that id",
    "a clinical Patient with no claims Patient is listed, not counted a defect",
    "several claims Patients naming one beneficiary are counted, never merged",
)


def build_crosswalk(
    clinical_patients: list[dict[str, Any]], claims_patients: list[dict[str, Any]]
) -> dict[str, Any]:
    """Link every claims-derived Patient to the clinical Patient with the same source id.

    The claims converter carries the source beneficiary id as the Patient's
    identifier; Synthea uses that same id as the clinical Patient's ``id``. The
    crosswalk is that equality, listed row by row, with both directions checked.
    A patient that the policy (``CROSSWALK_POLICY``) does not settle is reported
    under ``ambiguous`` and gets no link.
    """
    clinical_by_id: dict[str, list[dict[str, Any]]] = {}
    for patient in clinical_patients:
        clinical_by_id.setdefault(patient["id"], []).append(patient)
    duplicated_clinical = sorted(cid for cid, holders in clinical_by_id.items() if len(holders) > 1)
    rows: list[dict[str, str]] = []
    unmatched: list[dict[str, str]] = []
    ambiguous: list[dict[str, Any]] = []
    for patient in claims_patients:
        source_ids = beneficiary_identifiers(patient)
        row = {
            "claims_patient_id": patient["id"],
            "beneficiary_id": source_ids[0] if len(source_ids) == 1 else "",
            "clinical_patient_id": "",
        }
        if len(source_ids) > 1:
            ambiguous.append({**row, "beneficiary_ids": source_ids, "reason": "several beneficiary identifiers"})
        elif not source_ids:
            unmatched.append(row)
        elif source_ids[0] in duplicated_clinical:
            ambiguous.append({**row, "clinical_patient_id": source_ids[0], "reason": "several clinical Patients share the id"})
        elif source_ids[0] in clinical_by_id:
            rows.append({**row, "clinical_patient_id": source_ids[0]})
        else:
            unmatched.append(row)
    linked_clinical = {r["clinical_patient_id"] for r in rows}
    without_claims = sorted(set(clinical_by_id) - linked_clinical)
    return {
        "method": CROSSWALK_METHOD,
        "identifier_system": CROSSWALK_IDENTIFIER_SYSTEM,
        "policy": list(CROSSWALK_POLICY),
        "linked": rows,
        "claims_patients_unmatched": unmatched,
        "ambiguous": ambiguous,
        "clinical_patients_without_claims": without_claims,
        "claims_patients_sharing_a_beneficiary": len(rows) - len(linked_clinical),
    }


def seed_duplicates(
    patients: list[dict[str, Any]], kinds: tuple[str, ...] = DUPLICATE_KINDS
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Seed one duplicate per patient, a different kind for each.

    With several near-identical copies of one patient the matching task has no
    single right answer (every copy is as good as every other), so each patient
    gets exactly one duplicate and the kinds cycle across the patients.
    """
    seeded: list[dict[str, Any]] = []
    seeds: list[dict[str, str]] = []
    for index, original in enumerate(patients):
        kind = kinds[index % len(kinds)]
        duplicate = _patient_duplicate(original, kind)
        seeded.append(duplicate)
        seeds.append({"kind": kind, "original": original["id"], "duplicate": duplicate["id"]})
    return seeded, seeds


def _patient_duplicate(original: dict[str, Any], kind: str) -> dict[str, Any]:
    duplicate = copy.deepcopy(original)
    duplicate["id"] = f"seeded-{kind.replace('_', '-')}-{original['id']}"
    duplicate.pop("identifier", None)
    if kind == "name_transposition":
        name = duplicate["name"][0]
        name["family"], name["given"] = name["given"][0], [name["family"]]
    elif kind == "dob_off_by_one":
        birth = dt.date.fromisoformat(duplicate["birthDate"])
        duplicate["birthDate"] = (birth + dt.timedelta(days=1)).isoformat()
    elif kind == "nickname":
        given = duplicate["name"][0]["given"][0]
        duplicate["name"][0]["given"] = [_nickname(given)]
    elif kind != "exact_copy":
        raise ValueError(f"unknown duplicate kind {kind!r}")
    return duplicate


# Record-level duplicates for the deduplication step. The dedup tool works on
# clinical records, not on Patient resources (its own gold corpus is Conditions).
RECORD_TYPES = ("Condition", "Observation")
RECORD_DUPLICATE_KINDS = ("exact_copy", "date_shift_one_day", "text_only")
_DATE_FIELDS = ("onsetDateTime", "effectiveDateTime", "issued", "recordedDate")
_TEXT_FIELDS = ("text",)


def seed_record_duplicates(
    resources: list[dict[str, Any]], kinds: tuple[str, ...] = RECORD_DUPLICATE_KINDS
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Seed one duplicate of every applicable kind for each Condition and Observation.

    A kind that a record has no field for (for example a date shift on a record
    without a date) is skipped for that record and not counted.
    """
    seeded: list[dict[str, Any]] = []
    seeds: list[dict[str, str]] = []
    for original in resources:
        if original.get("resourceType") not in RECORD_TYPES:
            continue
        for kind in kinds:
            duplicate = copy.deepcopy(original)
            duplicate["id"] = f"seeded-{kind.replace('_', '-')}-{original['id']}"
            if kind == "date_shift_one_day":
                date_field = next((f for f in _DATE_FIELDS if isinstance(original.get(f), str) and len(original[f]) >= 10), None)
                if date_field is None:
                    continue
                day = dt.date.fromisoformat(original[date_field][:10]) + dt.timedelta(days=1)
                duplicate[date_field] = day.isoformat() + original[date_field][10:]
            elif kind == "text_only":
                code = duplicate.get("code") or {}
                if not isinstance(code, dict) or "text" not in code:
                    continue
                code["text"] = f"{code['text']} (re-recorded)"
            elif kind != "exact_copy":
                raise ValueError(f"unknown record duplicate kind {kind!r}")
            seeded.append(duplicate)
            seeds.append({"kind": kind, "original": original["id"], "duplicate": duplicate["id"]})
    return seeded, seeds


_NICKNAMES = {
    "anthony": "tony", "margaret": "maggie", "william": "bill", "robert": "bob",
    "richard": "rick", "elizabeth": "liz", "jennifer": "jenny", "charles": "chuck",
    "deborah": "debbie", "katherine": "kate", "patricia": "patty", "james": "jim",
    "barbara": "barb", "michael": "mike", "linda": "lin", "david": "dave",
    "sandra": "sandy", "thomas": "tom", "nancy": "nan", "dorothy": "dot",
    "arthur": "art", "andrew": "andy", "teodoro": "ted", "joseph": "joe",
    "daniel": "dan", "matthew": "matt", "jonathan": "jon", "benjamin": "ben",
}


def _nickname(given: str) -> str:
    return _NICKNAMES.get(given.lower(), given[:3])


def gold_pairs(
    originals: list[dict[str, Any]], seeds: list[dict[str, str]]
) -> list[dict[str, str]]:
    """Every pair among originals and seeds, labelled from the seed list alone."""
    ids = [p["id"] for p in originals] + [s["duplicate"] for s in seeds]
    duplicates = {tuple(sorted((s["original"], s["duplicate"]))): s["kind"] for s in seeds}
    pairs: list[dict[str, str]] = []
    for i, a in enumerate(ids):
        for b in ids[i + 1 :]:
            key = tuple(sorted((a, b)))
            kind = duplicates.get(key)
            pairs.append({"a": key[0], "b": key[1], "label": "duplicate" if kind else "non_duplicate", "kind": kind or "unrelated"})
    return pairs


def matching_corpus(
    originals: list[dict[str, Any]], seeded: list[dict[str, Any]], seeds: list[dict[str, str]]
) -> dict[str, Any]:
    """A corpus in the shape ``fhir4ds.matching.evaluation.evaluate_golden`` reads."""
    return {
        "description": "RT-B linkage corpus: clinical patients plus seeded duplicates",
        "generator": "rt_b.identity.seed_duplicates",
        "pairs": gold_pairs(originals, seeds),
        "patients": [*originals, *seeded],
    }


def dedup_corpus(
    records: list[dict[str, Any]], seeded: list[dict[str, Any]], seeds: list[dict[str, str]]
) -> dict[str, Any]:
    """A corpus in the shape ``fhir4ds.dedup.evaluation.evaluate_dedup_golden`` reads.

    Duplicate-hood is transitive: the original and every seeded copy of it form
    ONE cluster, so two copies of the same record are labelled duplicates too.
    Negatives are pairs of distinct ORIGINAL records of the same patient: two
    separate events, never a duplicate.
    """
    positives = {tuple(sorted((s["original"], s["duplicate"]))) for s in seeds}
    by_subject: dict[str, list[dict[str, Any]]] = {}
    for record in records:
        by_subject.setdefault(json.dumps(record.get("subject"), sort_keys=True), []).append(record)
    negatives: list[dict[str, str]] = []
    for group in by_subject.values():
        for i, a in enumerate(group):
            for b in group[i + 1 :]:
                if tuple(sorted((a["id"], b["id"]))) not in positives:
                    negatives.append({"a": a["id"], "b": b["id"], "kind": "distinct_events"})
    return {
        "description": "RT-B dedup corpus: clinical records plus seeded duplicates",
        "generator": "rt_b.identity.seed_record_duplicates",
        "resources": [*records, *seeded],
        "clusters": [
            {"members": sorted([original, *[s["duplicate"] for s in seeds if s["original"] == original]]),
             "expectedSurvivorRid": original, "kind": "+".join(sorted(s["kind"] for s in seeds if s["original"] == original))}
            for original in sorted({s["original"] for s in seeds})
        ],
        "negatives": sorted(negatives, key=lambda n: (n["a"], n["b"])),
    }
