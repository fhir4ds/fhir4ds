"""The identity envelope every derived workload artifact carries (PR119-R08).

A baseline, an assessment and a report projection are only meaningful for the
snapshot, the contract and the inputs they were computed from. Each artifact
therefore carries one :class:`WorkloadIdentity`, and every boundary where two
artifacts meet verifies the fields it shares (:func:`verify_identity`): a
mismatch is an :class:`IdentityError` naming the field, never a silent merge.

The snapshot identity is ``{"kind": "file", "sha256": ...}`` — the sha256 of the
snapshot FILE (:func:`file_snapshot_identity`) — or ``{"kind": "named", "name":
...}``, a non-empty string the caller gives for a connection that is not a
file (an in-memory database). There is no default: a connection without an
identity is an :class:`IdentityError`.
"""

from __future__ import annotations

import hashlib
import typing as _t
from dataclasses import dataclass
from pathlib import Path

from .contract import canonical_text

__all__ = [
    "IDENTITY_SCHEMA_VERSION",
    "IdentityError",
    "LibraryLoader",
    "WorkloadIdentity",
    "file_snapshot_identity",
    "named_snapshot_identity",
    "normalize_snapshot_identity",
    "verify_identity",
]

IDENTITY_SCHEMA_VERSION = "1"

#: the fields two artifacts must share to say the same thing about one snapshot
SHARED_FIELDS = ("workload_id", "workload_version", "contract_hash", "snapshot", "terminology")

SnapshotIdentity = _t.Mapping[str, str]

#: ``(alias, declared version) -> the included library's CQL text`` or ``None``
#: when the library is missing: the loader shape ``extract_workload``,
#: ``run_baseline`` and ``run_replay`` all take
LibraryLoader = _t.Callable[[str, "str | None"], "str | None"]


class IdentityError(ValueError):
    """An artifact was computed for another workload, contract, snapshot or
    terminology, or carries no identity at all."""


def file_snapshot_identity(path: Path) -> dict[str, str]:
    """The identity of a file-backed snapshot: the sha256 of its bytes."""
    digest = hashlib.sha256()
    with Path(path).open("rb") as file:
        for block in iter(lambda: file.read(1 << 20), b""):
            digest.update(block)
    return {"kind": "file", "sha256": digest.hexdigest()}


def named_snapshot_identity(name: str) -> dict[str, str]:
    """The identity of a snapshot that is not a file: what the caller says it
    is (an export id, a version). ``None`` or blank is an :class:`IdentityError`:
    an in-memory connection has no identity to default to."""
    if not isinstance(name, str) or not name.strip():
        raise IdentityError(
            "snapshot_identity is required: an in-memory connection has no file to hash, so the "
            "caller names the snapshot (an export id, a version); None or an empty string is refused"
        )
    return {"kind": "named", "name": name.strip()}


def normalize_snapshot_identity(value: str | SnapshotIdentity) -> dict[str, str]:
    """A snapshot identity as its mapping: a string names the snapshot, a
    mapping is ``{"kind": "file", "sha256": <64 hex>}`` or ``{"kind": "named",
    "name": <text>}``; anything else (``None`` included) is an :class:`IdentityError`."""
    if isinstance(value, str):
        return named_snapshot_identity(value)
    if isinstance(value, _t.Mapping):
        kind = value.get("kind")
        if kind == "named":
            name = value.get("name")
            if isinstance(name, str) and name.strip():
                return named_snapshot_identity(name)
        if kind == "file":
            sha256 = value.get("sha256")
            if isinstance(sha256, str) and len(sha256) == 64 and all(c in "0123456789abcdef" for c in sha256):
                return {"kind": "file", "sha256": sha256}
        raise IdentityError(
            f"snapshot identity {dict(value)!r} is not a file (kind 'file' with a sha256) or a named "
            "(kind 'named' with a name) snapshot"
        )
    raise IdentityError(
        "snapshot_identity is required: pass the snapshot file's identity (file_snapshot_identity) "
        f"or a name for an in-memory connection; got {value!r}"
    )


@dataclass(frozen=True)
class WorkloadIdentity:
    """What an artifact was computed from.

    ``contract_hash`` addresses the contract (and through it the library and
    include identities the contract records). ``terminology`` is the sorted
    URLs of every value set whose expansion was loaded. ``populations`` (label
    -> definition names) and ``parameters`` are the inputs of a baseline run;
    an artifact that evaluates no population leaves them ``None``.
    """

    workload_id: str
    workload_version: str
    contract_hash: str
    snapshot: dict[str, str]
    terminology: tuple[str, ...]
    populations: dict[str, tuple[str, ...]] | None = None
    parameters: dict[str, _t.Any] | None = None

    def to_dict(self) -> dict[str, _t.Any]:
        """JSON mapping; ``parameters`` is left out when there are none, so an
        artifact that evaluates no population carries no empty placeholder."""
        result: dict[str, _t.Any] = {
            "identity_version": IDENTITY_SCHEMA_VERSION,
            "workload_id": self.workload_id,
            "workload_version": self.workload_version,
            "contract_hash": self.contract_hash,
            "snapshot": dict(self.snapshot),
            "terminology": list(self.terminology),
            "populations": (
                {label: list(names) for label, names in sorted(self.populations.items())}
                if self.populations is not None else None
            ),
        }
        if self.parameters:
            result["parameters"] = self.parameters
        return result

    @classmethod
    def from_dict(cls, data: _t.Any, *, artifact: str = "artifact") -> WorkloadIdentity:
        """Read an envelope; a missing or malformed field is an :class:`IdentityError`
        naming it (an older file without an envelope names ``identity``)."""
        if not isinstance(data, _t.Mapping):
            raise IdentityError(
                f"the {artifact} carries no identity envelope (field 'identity' is missing or not a "
                "mapping): it was written before artifacts carried the identity of their snapshot "
                "and workload (PR119-R08); re-run extract, baseline and assess"
            )
        fields: dict[str, _t.Any] = {}
        for name in ("workload_id", "workload_version", "contract_hash"):
            value = data.get(name)
            if not isinstance(value, str) or not value:
                raise IdentityError(f"the {artifact} identity field {name!r} is missing or not a non-empty string")
            fields[name] = value
        try:
            fields["snapshot"] = normalize_snapshot_identity(data.get("snapshot"))
        except IdentityError as exc:
            raise IdentityError(f"the {artifact} identity field 'snapshot': {exc}") from exc
        terminology = data.get("terminology")
        if not isinstance(terminology, list) or not all(isinstance(url, str) and url for url in terminology):
            raise IdentityError(
                f"the {artifact} identity field 'terminology' is missing or not a list of value-set URLs"
            )
        fields["terminology"] = tuple(sorted(terminology))
        for name, maker in (("populations", _populations), ("parameters", _parameters)):
            value = data.get(name)
            fields[name] = None if value is None else maker(value, name, artifact)
        return cls(**fields)

def _populations(value: _t.Any, name: str, artifact: str) -> dict[str, tuple[str, ...]]:
    if not isinstance(value, _t.Mapping) or not all(
        isinstance(names, list) and names and all(isinstance(n, str) and n for n in names)
        for names in value.values()
    ):
        raise IdentityError(
            f"the {artifact} identity field {name!r} is not a mapping of label -> list of definition names"
        )
    return {str(label): tuple(str(n) for n in names) for label, names in value.items()}


def _parameters(value: _t.Any, name: str, artifact: str) -> dict[str, _t.Any]:
    if not isinstance(value, _t.Mapping):
        raise IdentityError(f"the {artifact} identity field {name!r} is not a mapping")
    return {str(key): item for key, item in value.items()}


def verify_identity(
    expected: WorkloadIdentity, given: WorkloadIdentity, *, artifact: str, fields: _t.Sequence[str] = SHARED_FIELDS,
) -> None:
    """``given`` (the identity an incoming artifact carries) must equal ``expected``
    on every field in ``fields``; the first difference is an :class:`IdentityError`
    naming the field and both values."""
    for field in fields:
        mine = getattr(expected, field)
        theirs = getattr(given, field)
        if field == "terminology":
            mine, theirs = sorted(mine), sorted(theirs)
        if mine != theirs:
            raise IdentityError(
                f"the {artifact} was computed for another {field}: it says {_short(theirs)!r}, this run "
                f"is {_short(mine)!r}; it does not describe this snapshot and workload, so it is refused"
            )


def _short(value: _t.Any) -> _t.Any:
    text = canonical_text(value)
    return value if len(text) <= 160 else text[:157] + "..."


def population_definitions(populations: _t.Mapping[str, str | _t.Sequence[str]]) -> dict[str, tuple[str, ...]]:
    """``{label -> definition names}`` of a population selection, as the
    envelope records it and as ``extract_workload`` takes it."""
    result: dict[str, tuple[str, ...]] = {}
    for label, definitions in populations.items():
        names = (definitions,) if isinstance(definitions, str) else tuple(str(d) for d in definitions)
        if not names:
            raise IdentityError(f"population {label!r} names no definition")
        result[str(label)] = names
    return result
