"""Value types for the CMS BCDA connector (FHIR4-138).

These are PURE STATE (engineering standards §3): no I/O, no clock, no network.
Two of them carry a protection rather than a behaviour:

* :class:`BCDACredentials` redacts its ``repr``/``str`` so a debugger, a log
  formatter or an accidental ``print(vars(...))`` cannot expose the secret;
* every other type holds only what is safe to log, so a report can be printed
  as-is.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from .errors import BCDAConfigError, BCDAJobError

__all__ = [
    "BCDACredentials",
    "BCDAEnvironment",
    "BCDAJob",
    "BCDASyncReport",
    "DEFAULT_RESOURCE_TYPES",
    "DownloadedFile",
    "ErrorIssue",
    "ErrorReport",
    "ExportManifest",
    "ISSUE_SEVERITIES_THAT_RAISE",
    "KNOWN_RESOURCE_TYPES",
    "ON_PARTIAL_ERROR_POLICIES",
    "ENVIRONMENTS",
    "validate_resource_types",
]

#: Environment name -> API base URL. ``sandbox`` holds synthetic data and is open
#: to anyone; ``production`` is real Medicare claims behind CMS model-entity
#: onboarding. Both expose the same endpoints and workflow.
ENVIRONMENTS: Mapping[str, str] = {
    "sandbox": "https://sandbox.bcda.cms.gov",
    "production": "https://api.bcda.cms.gov",
}

#: A valid environment alias, so callers can pass either the name or the URL.
BCDAEnvironment = str

#: Env var NAMES the credentials are read from. The connector never accepts a
#: credential on the command line, so a secret cannot reach the process argv.
CLIENT_ID_ENV = "BCDA_CLIENT_ID"
CLIENT_SECRET_ENV = "BCDA_CLIENT_SECRET"

#: How long a token lasts, per CMS: ``expires_in`` is 1200 s. Refreshed this many
#: seconds early so no request is built against a token that dies in flight.
TOKEN_LIFETIME_SECONDS = 1200
TOKEN_REFRESH_MARGIN_SECONDS = 60

#: Partial-error policies (FHIR4-138 design §3.3). There is deliberately no
#: "ignore": an error file is either fatal or reported, never dropped.
ON_PARTIAL_ERROR_POLICIES = ("raise", "warn")

#: ``OperationOutcome.issue[].severity`` values that mean "resources are missing".
ISSUE_SEVERITIES_THAT_RAISE = frozenset({"error", "fatal"})

#: BCDA v3 resource types (CMS "Access Claims Data").
KNOWN_RESOURCE_TYPES: tuple[str, ...] = ("ExplanationOfBenefit", "Patient", "Coverage")
DEFAULT_RESOURCE_TYPES: tuple[str, ...] = KNOWN_RESOURCE_TYPES

#: FHIR ``ResourceType`` lexical space (e.g. ``Patient``, ``ExplanationOfBenefit``).
_RESOURCE_TYPE_RE = re.compile(r"\A[A-Z][A-Za-z0-9]+\Z")


def validate_resource_types(resource_types: Sequence[str]) -> tuple[str, ...]:
    """Validate and normalize a sequence of FHIR resource type names for ``_type``.

    Rejects bare strings (which are ``Sequence[str]`` in Python and would otherwise
    iterate character-by-character), empty sequences, blank entries, and malformed
    names before any request is built. Any valid FHIR ``ResourceType`` lexical token
    is permitted so endpoints adding resource types beyond ``KNOWN_RESOURCE_TYPES``
    keep working.
    """
    if isinstance(resource_types, (str, bytes)) or not isinstance(resource_types, Sequence):
        raise BCDAConfigError(
            "resource_types must be a sequence of FHIR resource type names, "
            f"got {type(resource_types).__name__}"
        )
    if not resource_types:
        raise BCDAConfigError("resource_types must name at least one resource type")
    normalized: list[str] = []
    for item in resource_types:
        if not isinstance(item, str):
            raise BCDAConfigError(
                f"resource_types entries must be strings, got {type(item).__name__}"
            )
        name = item.strip()
        if not name or not _RESOURCE_TYPE_RE.match(name):
            raise BCDAConfigError(
                f"invalid FHIR resource type {item!r}; expected names like "
                f"{', '.join(KNOWN_RESOURCE_TYPES)}"
            )
        normalized.append(name)
    return tuple(normalized)


@dataclass(frozen=True)
class BCDACredentials:
    """A client id / secret pair whose text forms are redacted.

    The secret is stored, because it must be sent; it simply cannot be *printed*.
    ``__repr__``, ``__str__`` and ``__format__`` all show ``***``.
    """

    client_id: str
    client_secret: str = field(repr=False)

    def __post_init__(self) -> None:
        if not isinstance(self.client_id, str) or not self.client_id.strip():
            raise BCDAConfigError("BCDA client id must be a non-empty string")
        if not isinstance(self.client_secret, str) or not self.client_secret.strip():
            raise BCDAConfigError("BCDA client secret must be a non-empty string")

    def __repr__(self) -> str:  # pragma: no cover - exercised via test_secrets
        return f"BCDACredentials(client_id={self.client_id!r}, client_secret='***')"

    __str__ = __repr__

    @classmethod
    def from_env(
        cls,
        *,
        client_id_env: str = CLIENT_ID_ENV,
        client_secret_env: str = CLIENT_SECRET_ENV,
        environ: Mapping[str, str] | None = None,
    ) -> BCDACredentials:
        """Read the credentials from the environment, BY NAME.

        A missing or blank variable is a typed error naming the variable. An
        empty credential must never be constructed: it would produce a confusing
        ``400`` from CMS instead of an actionable message here.
        """
        source = os.environ if environ is None else environ
        client_id = source.get(client_id_env)
        client_secret = source.get(client_secret_env)
        missing = [
            name
            for name, value in (
                (client_id_env, client_id),
                (client_secret_env, client_secret),
            )
            if not (isinstance(value, str) and value.strip())
        ]
        if missing:
            raise BCDAConfigError(
                f"missing BCDA credential environment variable(s): {', '.join(missing)}. "
                "Set them to the client id and secret issued by CMS (the sandbox "
                "publishes sample credentials on bcda.cms.gov). Credentials are "
                "read from the environment only and are never accepted as arguments."
            )
        return cls(client_id=client_id.strip(), client_secret=client_secret.strip())


@dataclass(frozen=True)
class BCDAJob:
    """An export job as CMS knows it: its id, its status URL, and the request."""

    job_id: str
    status_url: str
    request: str | None = None


@dataclass(frozen=True)
class ExportManifest:
    """The ``200`` body of a finished export job.

    ``output`` is a list of ``{type, url}`` and may contain **several entries for
    the same type** (measured: the all-types sandbox export splits
    ``ExplanationOfBenefit`` across two files). ``error`` holds
    ``OperationOutcome`` files, one entry per output file plus a
    ``warnings-and-info`` file.
    """

    job_id: str | None
    transaction_time: str | None
    request: str | None
    requires_access_token: bool | None
    output: tuple[Mapping[str, Any], ...] = ()
    error: tuple[Mapping[str, Any], ...] = ()

    @classmethod
    def from_response(cls, payload: Mapping[str, Any]) -> ExportManifest:
        if not isinstance(payload, Mapping):
            raise BCDAJobError("export manifest must be a JSON object")

        def _entries(key: str) -> tuple[Mapping[str, Any], ...]:
            raw = payload.get(key)
            if raw is None:
                return ()
            if not isinstance(raw, list):
                raise BCDAJobError(
                    f"export manifest '{key}' must be a JSON array, got {type(raw).__name__}"
                )
            entries: list[Mapping[str, Any]] = []
            for index, entry in enumerate(raw):
                if not isinstance(entry, Mapping):
                    raise BCDAJobError(
                        f"export manifest {key}[{index}] must be a JSON object, "
                        f"got {type(entry).__name__}"
                    )
                url = entry.get("url")
                if not isinstance(url, str) or not url.strip():
                    raise BCDAJobError(
                        f"export manifest {key}[{index}] must have a non-empty string 'url'"
                    )
                entries.append(entry)
            return tuple(entries)

        requires = payload.get("requiresAccessToken")
        return cls(
            job_id=str(payload["JobID"]) if payload.get("JobID") is not None else None,
            transaction_time=(
                str(payload["transactionTime"]) if payload.get("transactionTime") else None
            ),
            request=str(payload["request"]) if payload.get("request") else None,
            requires_access_token=bool(requires) if requires is not None else None,
            output=_entries("output"),
            error=_entries("error"),
        )

    def urls_for_type(self, resource_type: str) -> tuple[str, ...]:
        """Every file URL carrying ``resource_type`` — there can be more than one."""
        return tuple(
            entry["url"] for entry in self.output if entry.get("type") == resource_type
        )

    @property
    def resource_types(self) -> tuple[str, ...]:
        return tuple(sorted({str(entry.get("type")) for entry in self.output}))


@dataclass(frozen=True)
class DownloadedFile:
    """One file fetched from CMS and written to a private temp path."""

    url: str
    resource_type: str | None
    path: str
    decoded_bytes: int
    is_error_file: bool = False


@dataclass(frozen=True)
class ErrorIssue:
    """One ``OperationOutcome.issue`` from a BCDA error file."""

    severity: str
    code: str
    diagnostics: str | None = None


@dataclass(frozen=True)
class ErrorReport:
    """What the manifest's ``error`` files contained.

    Severity decides the outcome (design D-004): ``has_blocking_errors`` is True
    when any issue is ``error`` or ``fatal``. Warning-only content is reported
    but never blocks.
    """

    files: tuple[str, ...] = ()
    issues: tuple[ErrorIssue, ...] = ()

    @property
    def issue_counts(self) -> dict[tuple[str, str], int]:
        counts: dict[tuple[str, str], int] = {}
        for issue in self.issues:
            key = (issue.severity, issue.code)
            counts[key] = counts.get(key, 0) + 1
        return counts

    @property
    def has_blocking_errors(self) -> bool:
        return any(i.severity in ISSUE_SEVERITIES_THAT_RAISE for i in self.issues)

    @property
    def is_empty(self) -> bool:
        return not self.files

    def summary(self) -> str:
        counts = "; ".join(
            f"{n} x {sev}/{code}" for (sev, code), n in sorted(self.issue_counts.items())
        )
        return f"{len(self.files)} error file(s): {counts or 'no issues'}"


@dataclass(frozen=True)
class BCDASyncReport:
    """The outcome of a sync. Safe to log in full — it holds no secrets."""

    job_id: str | None
    transaction_time: str | None
    request: str | None
    environment: str
    resumed: bool
    rows_by_type: Mapping[str, int] = field(default_factory=dict)
    total_rows: int = 0
    files: tuple[str, ...] = ()
    error_report: ErrorReport | None = None

    def __str__(self) -> str:
        rows = ", ".join(f"{t}={n}" for t, n in sorted(self.rows_by_type.items()))
        text = (
            f"BCDA sync job={self.job_id} env={self.environment}"
            f"{' (resumed)' if self.resumed else ''}\n"
            f"  transactionTime: {self.transaction_time}\n"
            f"  rows: {rows or 'none'} (total {self.total_rows})"
        )
        if self.error_report is not None and not self.error_report.is_empty:
            text += f"\n  errors: {self.error_report.summary()}"
        return text


def severities_in(issues: Sequence[ErrorIssue]) -> frozenset[str]:
    """The distinct severities among ``issues``."""
    return frozenset(i.severity for i in issues)
