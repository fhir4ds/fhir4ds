"""RT-A: reference datasets and the repeatable runner (AMUX-334).

``rt_a`` prepares a tier (slice, closure, crosswalk, variants, gold, digests), inventories
the datasets and runs the reference stages. It extends the layout RT-B established; the
rules of RT-B (``rt_b.reconcile``, ``rt_b.synthea``, ``rt_b.identity``) are reused, not forked.
Like ``rt_b`` it calls public ``fhir4ds`` names only and derives every expected value from
source files, never from engine output.
"""
