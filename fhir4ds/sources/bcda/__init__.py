"""CMS Beneficiary Claims Data API (BCDA) v3 connector (FHIR4-138).

``BCDASource`` runs a BCDA export job end to end — token, start, poll,
download — and lands the FHIR R4 NDJSON in DuckDB through the existing
``FHIRDataLoader``, so every CQL measure, ViewDefinition and FHIRPath query in
fhir4ds works over the result unchanged.

    from fhir4ds.sources import BCDACredentials, BCDASource

    source = BCDASource(BCDACredentials.from_env())      # BCDA_CLIENT_ID / _SECRET
    con = fhir4ds.create_connection(source=source)       # mounts an EMPTY 'resources' view
    report = source.sync(con)                            # runs the export; lands the claims
    print(report)                                        # rows per type, transactionTime

Mounting never touches the network. An export runs only when you call ``sync``
(or opt in with ``sync_on_register=True``).

Design: ``fhir4ds-private/docs/architecture/plans/FEATURE_CMS_BCDA_CONNECTOR.md``.
"""

from fhir4ds.sources.bcda.client import (
    BCDAClient,
    HttpResponse,
    Transport,
    UrllibTransport,
    redirect_refusing_handler,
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
    "redirect_refusing_handler",
    "Transport",
    "UrllibTransport",
]
