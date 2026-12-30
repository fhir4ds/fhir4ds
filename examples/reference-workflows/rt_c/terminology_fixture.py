"""The synthetic terminology database RT-C enriches against.

Three tables in the schema medterm4ds's shipped builders write (``mrconso``, ``mrrel``,
``mrsat``), filled with hand-written, invented rows only — no licensed content. The
spelling of every code below is chosen for this workflow, not taken from a vocabulary.
The workflow builds its own fixture (public API only, REV-D-001): it does not import the
enrichment package's test support. The rows are the ones the RT-C cases were authored
against and must stay in step with ``CASES`` in ``rt_c/enrichment.py``.

Outcome each row is there to produce through ``enrich_codes`` (measured):

ICD-10-CM atoms are dotted, as UMLS stores them: an undotted CCLF spelling (``E119``)
does not join its atom (measured). NDCs are hyphenated; the engine normalises them itself.

=====================================  ==========================================================
coding                                 outcome
=====================================  ==========================================================
ICD10CM ``E11.9``                      auto_enriched -> SNOMEDCT_US ``44054006`` (same CUI)
ICD10CM ``I21.9``                      validated (no SNOMED target in this fixture)
ICD10CM ``I21.4`` (SUPPRESS ``O``)     inactive
ICD10CM ``Z99.999``                    unresolved
CPT ``99213`` (SUPPRESS ``O``)         inactive
CPT ``99214``                          validated
HCPCS ``G0008``                        unresolved (absent)
NDC ``00093-7267-10``                  auto_enriched -> RXNORM ``6809``
NDC ``00173-0681-10``                   auto_enriched -> RXNORM ``861004``
NDC ``99999-9999-99``                  unresolved
=====================================  ==========================================================
"""

from __future__ import annotations

from pathlib import Path

import duckdb

#: Vocabulary codes the tests refer to by name.
ICD_AUTO = "E11.9"
ICD_VALIDATED = "I21.9"
ICD_INACTIVE = "I21.4"
ICD_UNKNOWN = "Z99.999"
CPT_INACTIVE = "99213"
CPT_VALIDATED = "99214"
NDC_METFORMIN_500 = "00093-7267-10"
NDC_METFORMIN_850 = "00173-0681-10"
NDC_UNKNOWN = "99999-9999-99"
SNOMED_TARGET = "44054006"
RXNORM_500 = "6809"
RXNORM_850 = "861004"

# (CODE, TTY, STR, AUI, SUPPRESS, SAB, CUI)
_ATOMS = [
    (
        SNOMED_TARGET,
        "PT",
        "Diabetes mellitus type 2 (disorder)",
        "A44054006",
        "N",
        "SNOMEDCT_US",
        "C0014674",
    ),
    (
        ICD_AUTO,
        "PT",
        "Type 2 diabetes mellitus with hyperglycemia",
        "AE119",
        "N",
        "ICD10CM",
        "C0014674",
    ),
    (
        ICD_VALIDATED,
        "PT",
        "Acute myocardial infarction, unspecified",
        "AI219",
        "N",
        "ICD10CM",
        "C0027051",
    ),
    (
        ICD_INACTIVE,
        "PT",
        "Acute myocardial infarction, unspecified",
        "AI214",
        "O",
        "ICD10CM",
        "C0027051",
    ),
    (CPT_INACTIVE, "PT", "Office visit", "A99213", "O", "CPT", "CV99213"),
    (CPT_VALIDATED, "PT", "Office visit, established patient", "A99214", "N", "CPT", "CV99214"),
    (RXNORM_500, "IN", "metFORMIN", "A6809", "N", "RXNORM", "C0025100"),
    (
        "860977",
        "SBD",
        "24 HR metformin hydrochloride 500 MG Extended Release Oral Tablet",
        "A860977",
        "N",
        "RXNORM",
        "C1mfxr",
    ),
    (RXNORM_850, "IN", "metformin hydrochloride 850 MG", "A861004", "N", "RXNORM", "C1mfx850"),
    (
        "861006",
        "SBD",
        "metformin hydrochloride 850 MG Oral Tablet",
        "A861006",
        "N",
        "RXNORM",
        "C1mfx850",
    ),
]

# (AUI1, AUI2, RELA, REL)
_EDGES = [("AI214", "AI219", "replaced_by", "RB")]

# (CODE, SAB, ATN, ATV): RxNorm attributes carrying the 11-digit NDC.
_NDCS = [
    (RXNORM_500, "RXNORM", "NDC", "00093726710"),
    (RXNORM_850, "RXNORM", "NDC", "00173068110"),
    # the 11-digit spelling of the claims fixture's 4-4-2 NDC ``0002-0821-01``
    (RXNORM_850, "RXNORM", "NDC", "00002082101"),
]


def build_terminology_db(
    path: Path | str,
    *,
    extra_ndcs: list[tuple] | None = None,
    extra_atoms: list[tuple] | None = None,
    extra_edges: list[tuple] | None = None,
) -> Path:
    """Write the synthetic terminology database; ``extra_ndcs`` adds mrsat rows."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        path.unlink()
    con = duckdb.connect(str(path))
    try:
        con.execute(
            "CREATE TABLE mrconso (CODE VARCHAR, TTY VARCHAR, STR VARCHAR, AUI VARCHAR,"
            " SUPPRESS VARCHAR, SAB VARCHAR, CUI VARCHAR)"
        )
        con.executemany(
            "INSERT INTO mrconso VALUES (?, ?, ?, ?, ?, ?, ?)", _ATOMS + list(extra_atoms or ())
        )
        con.execute("CREATE TABLE mrrel (AUI1 VARCHAR, AUI2 VARCHAR, RELA VARCHAR, REL VARCHAR)")
        con.executemany("INSERT INTO mrrel VALUES (?, ?, ?, ?)", _EDGES + list(extra_edges or ()))
        con.execute("CREATE TABLE mrsat (CODE VARCHAR, SAB VARCHAR, ATN VARCHAR, ATV VARCHAR)")
        con.executemany("INSERT INTO mrsat VALUES (?, ?, ?, ?)", _NDCS + list(extra_ndcs or ()))
    finally:
        con.close()
    return path
