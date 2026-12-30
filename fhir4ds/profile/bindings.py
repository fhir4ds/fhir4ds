"""The engine-side functions ``compare`` needs, handed to it (plan 5.6).

``fhir4ds.profile.compare`` is pure analysis (INV-7) but must use the plan's
own comparator and identity check rather than a copy of either. Both live in
packages whose ``__init__`` imports DuckDB (``fhir4ds.dqm``: the engine and
the translator; ``fhir4ds.workload``: the replay connection), so the pure
module cannot import them. This module is, with ``capture``, one of the two
modules of the package allowed to import those packages; it only binds:

* :func:`classify_results` — ``content_digest.classify``, the comparator the
  capture's ``measure_content`` comes from (``same | order | content |
  missing``);
* :func:`verify_identity_field` — ``WorkloadIdentity.verify_identity`` over
  ONE field, so a refusal names the field that differs.
"""

from __future__ import annotations

from .schema import Profile

__all__ = ["classify_results", "verify_identity_field"]

import fhir4ds  # noqa: E402,F401  (the engine import that makes the packages importable)
from fhir4ds.dqm.tests.conformance.content_digest import classify  # noqa: E402
from fhir4ds.workload.identity import WorkloadIdentity, verify_identity  # noqa: E402

classify_results = classify


def verify_identity_field(expected: Profile, given: Profile, field_name: str) -> None:
    """Raise ``IdentityError`` when ``given``'s identity differs from
    ``expected``'s on ``field_name`` (read from each profile's envelope)."""
    verify_identity(
        WorkloadIdentity.from_dict(expected.identity.workload, artifact="profile"),
        WorkloadIdentity.from_dict(given.identity.workload, artifact="profile"),
        artifact="profile",
        fields=(field_name,),
    )
