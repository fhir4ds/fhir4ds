"""CMS Beneficiary Claims Data API (BCDA) v3 connector (FHIR4-138).

``BCDASource`` runs a BCDA export job end to end — token, start, poll,
download — and lands the FHIR R4 NDJSON in DuckDB through the existing
``FHIRDataLoader``, so every CQL measure, ViewDefinition and FHIRPath query in
fhir4ds works over the result unchanged.

    from fhir4ds.sources import BCDACredentials, BCDASource

    source = BCDASource(BCDACredentials.from_env())          # BCDA_CLIENT_ID / _SECRET
    con = fhir4ds.create_connection(source=source)           # sync + mount 'resources'
    print(source.last_report)                                # rows per type, transactionTime

Design: ``fhir4ds-private/docs/architecture/plans/FEATURE_CMS_BCDA_CONNECTOR.md``.
"""

from fhir4ds.sources.bcda.client import (
    BCDAClient,
    HttpResponse,
    NoRedirect,
    Transport,
    UrllibTransport,
)
from fhir4ds.sources.bcda.errors import (
    BCDAAuthError,
    BCDAConfigError,
    BCDAError,
    BCDAJobError,
    BCDAPartialError,
    BCDARateLimited,
    BCDATransportError,
)
from fhir4ds.sources.bcda.source import BCDASource
from fhir4ds.sources.bcda.types import (
    BCDACredentials,
    BCDAJob,
    BCDASyncReport,
    ErrorIssue,
    ErrorReport,
    ExportManifest,
)

__all__ = [
    "BCDAClient",
    "BCDACredentials",
    "BCDAError",
    "BCDAAuthError",
    "BCDAConfigError",
    "BCDAJob",
    "BCDAJobError",
    "BCDAPartialError",
    "BCDARateLimited",
    "BCDASource",
    "BCDASyncReport",
    "BCDATransportError",
    "ErrorIssue",
    "ErrorReport",
    "ExportManifest",
    "HttpResponse",
    "NoRedirect",
    "Transport",
    "UrllibTransport",
]
