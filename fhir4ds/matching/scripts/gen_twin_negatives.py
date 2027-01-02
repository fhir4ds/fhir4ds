#!/usr/bin/env python3
"""Generate the household-twin labeled corpus for the matching precision gate.

Deterministic (no randomness) labeled corpus of Patient PAIRS for the
scenario the golden corpus cannot see (QA-D14-001 / QA-D14-002): two
records of ONE household — same family name, same birthDate, same phone,
same street, no identifiers — whose given names DIFFER. The given name is
the only discriminator, so these pairs are negatives unless the two given
names can be variants of one name:

- ``initial_pair``    distinct initials ("A." vs "E.") — an initial that IS
                      the other side's first letter is the documented
                      ``ABBREV_INITIALS`` convention and stays a match;
- ``short_pair``      two different short given names ("Jo" vs "Ja");
- ``mixed_script``    mixed-script look-alikes ("Alex" vs "Аlex");
- ``long_pair``       two different longer given names ("Mary" vs "Myra")
                      with no nickname relation, including a <= 3-letter
                      side that is no documented diminutive ("Eve" vs
                      "Eva"): a shared first letter or prefix alone is not
                      a relation (``fuzzy.EMBED_VARIANT_MIN_LEN``). A
                      KNOWN nickname of the other side ("Leo" vs "Leon",
                      "Evelyn" vs "Eve", "Martha" vs "Mat" — the ONC
                      corpus labels them ``given_nickname``) is a
                      ``variant_positive``, not a twin negative (REV2C-008);
- ``placeholder_pair`` placeholder newborn names ("Babyboy" vs "Babygirl").

Plus ``variant_positive`` pairs — genuine variants the Category-1 fuzzy
comparators reject and only the embedding rules E2/E3 link ("Justin" vs
"Justus") — and ``nickname_positive`` pairs, which the nickname table
links in Category-1 — so the same gate also pins the E-rules' recall contribution.

Generator discipline (as ``scripts/gen_matching_golden.py``): every pair is
verified against the engine at generation time — no negative may be linked
under the DEFAULT rule table, every positive must be linked by an E-rule —
and every non-placeholder negative's given pair must land in a raw
``name_distance_band`` (otherwise the fixture would not exercise the
E-rules). A violation raises; the generator is then adjusted, not the
engine.

Usage:

    PYTHONPATH=. python3 -m fhir4ds.matching.scripts.gen_twin_negatives \
        [--out fhir4ds/matching/tests/fixtures/twin_negatives.json]
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
from pathlib import Path

import duckdb

from ..engine import match_patient
from ..name_embedding import name_distance_band
from ..normalizers import norm_text
from ..rules import patient_rules_with_embedding
from ..store import create_matching_tables, index_patient

DEFAULT_OUT = (
    Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "twin_negatives.json"
)

SURNAMES = [
    "Alvarez", "Bennett", "Carver", "Delgado", "Ellison", "Ferraro", "Gutierrez",
    "Hollis", "Iverson", "Jansen", "Kowalski", "Lindqvist", "Moreau", "Nakamura",
    "Okafor", "Petrakis", "Quintana", "Reyes", "Sandoval", "Thatcher", "Ueda",
    "Vasquez", "Whitfield", "Xiong", "Yilmaz", "Zimmerman",
]
BASE_DOB = dt.date(1980, 1, 1)

# (given a, given b) per kind — see the module docstring.
NEGATIVES: dict[str, list[tuple[str, str]]] = {
    "initial_pair": [
        ("A.", "E."), ("J", "M"), ("X", "Z"), ("T.", "W"), ("D", "K."), ("B.", "S"),
    ],
    "short_pair": [
        ("Jo", "Ja"), ("Bo", "Be"), ("Amy", "Ann"), ("Li", "Lu"), ("Mia", "Max"),
        ("Eva", "Eli"), ("Sam", "Saul"), ("Kim", "Kit"),
    ],
    "mixed_script": [
        ("Alex", "Аlex"), ("Nina", "Ninа"), ("Dan", "Dаn"), ("Mara", "Mаra"),
        ("Ivan", "Ivаn"), ("Petr", "Pеtr"),
    ],
    "long_pair": [
        ("Jessica", "Rebecca"), ("Jonathan", "Kathryn"),
        ("Rick", "Nick"), ("Becky", "Abbey"),
        ("Eve", "Eva"), ("Leo", "Lex"), ("Mat", "Mia"),
    ],
    "placeholder_pair": [
        ("Babyboy", "Babygirl"), ("Babyboy", "Jane"), ("Baby Girl", "Baby Boy"),
    ],
}
# Sourced nickname pairs the corpus labels one name (PyPI ``nicknames``
# names.csv; see normalizers._NICKNAME_GROUPS): the nickname table admits
# them, so Category-1 links them before any E-rule is reached.
NICKNAME_POSITIVES: list[tuple[str, str]] = [
    ("Leo", "Leon"), ("Evelyn", "Eve"), ("Martha", "Mat"),
]
E_POSITIVES: list[tuple[str, str]] = [
    ("Justin", "Justus"), ("Heather", "Hetty"), ("Roberta", "Robbie"),
    ("Debra", "Debbie"),
    ("Mohammed", "Muhummad"), ("Rosa", "Rose"), ("Nicholas", "Nico"),
    ("Edna", "Edny"), ("Johann", "John"),
]


def _household(index: int) -> dict:
    return {
        "family": SURNAMES[index % len(SURNAMES)],
        "dob": (BASE_DOB + dt.timedelta(days=17 * index)).isoformat(),
        "phone": f"{200 + index:03d}555{index:04d}",
        "line": [f"{100 + index} Oak Street"],
    }


def _patient(pid: str, given: str, home: dict, gender: str) -> dict:
    return {
        "resourceType": "Patient",
        "id": pid,
        "gender": gender,
        "name": [{"use": "official", "family": home["family"], "given": [given]}],
        "birthDate": home["dob"],
        "telecom": [{"system": "phone", "value": home["phone"]}],
        "address": [{"line": home["line"], "city": "Springfield", "state": "IL",
                     "postalCode": "62704"}],
    }


def _pair_decision(a: dict, b: dict):
    conn = duckdb.connect()
    create_matching_tables(conn)
    index_patient(conn, b)
    return match_patient(conn, a, exclude=frozenset({a["id"]}))


def build_corpus() -> dict:
    patients: list[dict] = []
    pairs: list[dict] = []
    index = 0
    for kind, given_pairs in NEGATIVES.items():
        for given_a, given_b in given_pairs:
            index += 1
            home = _household(index)
            slug = kind.replace("_", "-")
            pid_a, pid_b = f"twin-{slug}-{index:03d}-a", f"twin-{slug}-{index:03d}-b"
            patients.append(_patient(pid_a, given_a, home, "male"))
            patients.append(_patient(pid_b, given_b, home, "female"))
            pairs.append({"a": pid_a, "b": pid_b, "kind": kind, "label": "non_duplicate",
                          "given": [given_a, given_b]})
    for kind, slug, given_pairs in (
        ("variant_positive", "variant", E_POSITIVES),
        ("nickname_positive", "nickname", NICKNAME_POSITIVES),
    ):
        for given_a, given_b in given_pairs:
            index += 1
            home = _household(index)
            pid_a, pid_b = f"twin-{slug}-{index:03d}-a", f"twin-{slug}-{index:03d}-b"
            patients.append(_patient(pid_a, given_a, home, "female"))
            patients.append(_patient(pid_b, given_b, home, "female"))
            pairs.append({"a": pid_a, "b": pid_b, "kind": kind,
                          "label": "duplicate", "given": [given_a, given_b]})
    return {
        "description": __doc__.split("\n\n")[0],
        "generator": "fhir4ds/matching/scripts/gen_twin_negatives.py",
        "patients": patients,
        "pairs": pairs,
    }


def self_check(corpus: dict) -> None:
    by_id = {p["id"]: p for p in corpus["patients"]}
    e_ids = {r.rule_id for r in patient_rules_with_embedding() if r.rule_id.startswith("E")}
    for pair in corpus["pairs"]:
        a, b = by_id[pair["a"]], by_id[pair["b"]]
        result_ab = _pair_decision(a, b)
        result_ba = _pair_decision(b, a)
        if pair["label"] == "non_duplicate":
            for result in (result_ab, result_ba):
                if result.outcome == "match":
                    raise SystemExit(
                        f"negative pair linked: {pair['given']} via {result.rule_id} "
                        f"{result.evidence}")
            if pair["kind"] != "placeholder_pair":
                na, nb = (norm_text(g) for g in pair["given"])
                if name_distance_band(na, nb) is None:
                    raise SystemExit(
                        f"negative pair is not banded by the raw model (the fixture "
                        f"would not exercise the E-rules): {pair['given']}")
        elif pair["kind"] == "nickname_positive":
            for result in (result_ab, result_ba):
                if result.outcome != "match":
                    raise SystemExit(
                        f"nickname pair not linked: {pair['given']} -> "
                        f"{result.outcome} {result.rule_id}")
        else:
            for result in (result_ab, result_ba):
                if result.outcome != "match" or result.rule_id not in e_ids:
                    raise SystemExit(
                        f"positive pair not linked by an E-rule: {pair['given']} -> "
                        f"{result.outcome} {result.rule_id}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT)
    parser.add_argument("--no-selfcheck", action="store_true")
    args = parser.parse_args(argv)
    corpus = build_corpus()
    if not args.no_selfcheck:
        self_check(corpus)
    args.out.write_text(json.dumps(corpus, indent=1, ensure_ascii=False) + "\n",
                        encoding="utf-8")
    labels = [p["label"] for p in corpus["pairs"]]
    print(f"wrote {args.out}: {len(corpus['patients'])} patients, "
          f"{labels.count('duplicate')} duplicates, "
          f"{labels.count('non_duplicate')} non-duplicates")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
