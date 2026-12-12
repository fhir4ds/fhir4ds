"""ONE opt-in test against the real BCDA sandbox (FHIR4-138 §6).

Skips — never fails — when ``BCDA_CLIENT_ID`` / ``BCDA_CLIENT_SECRET`` are not
set. CMS publishes sample sandbox credentials publicly on bcda.cms.gov, but they
are deliberately NOT committed here: set them in the environment to run this.

Run with::

    BCDA_CLIENT_ID=… BCDA_CLIENT_SECRET=… pytest fhir4ds/sources/tests/integration/test_bcda_sandbox.py -q

A shared sandbox can rate-limit or pause; a failure here is a signal to re-run,
not proof the connector is broken (the protocol itself is pinned offline by
``tests/unit/bcda``).
"""

from __future__ import annotations

import logging
import os

import duckdb
import pytest

from fhir4ds.sources.bcda.errors import BCDAConfigError
from fhir4ds.sources.bcda.source import BCDASource
from fhir4ds.sources.bcda.types import BCDACredentials

pytestmark = pytest.mark.integration

_REASON = (
    "set BCDA_CLIENT_ID and BCDA_CLIENT_SECRET to the sandbox sample credentials "
    "CMS publishes on https://bcda.cms.gov (search 'sandbox credentials')"
)


def _credentials() -> BCDACredentials | None:
    try:
        return BCDACredentials.from_env()
    except BCDAConfigError:
        return None


@pytest.mark.skipif(
    not (os.environ.get("BCDA_CLIENT_ID") and os.environ.get("BCDA_CLIENT_SECRET")),
    reason=_REASON,
)
def test_sandbox_export_lands_claims_and_runs_a_view(caplog: pytest.LogCaptureFixture) -> None:
    """Card acceptance: the sample set loads, counts are reported, a view runs."""
    import fhir4ds
    from fhir4ds.viewdef import SQLGenerator, parse_view_definition

    creds = _credentials()
    assert creds is not None

    con = duckdb.connect(config={"allow_unsigned_extensions": True})
    fhir4ds.register(con)

    # The sandbox ALWAYS reports per-beneficiary errors (design §3.3: 6 of 100
    # synthetic beneficiaries cannot be resolved), so the real run needs the
    # opt-in policy. The report must still describe them.
    with caplog.at_level(logging.INFO):
        source = BCDASource(credentials=creds, environment="sandbox", on_partial_error="warn")
        report = source.sync(con)

    assert report.total_rows > 0
    for resource_type in ("ExplanationOfBenefit", "Patient", "Coverage"):
        assert report.rows_by_type.get(resource_type, 0) > 0, (
            f"the sandbox export carried no {resource_type}: {report.rows_by_type}"
        )
    assert report.transaction_time

    source.register(con)
    count = con.execute(
        "SELECT count(*) FROM resources WHERE resourceType = 'ExplanationOfBenefit'"
    ).fetchone()[0]
    assert count == report.rows_by_type["ExplanationOfBenefit"]

    view = parse_view_definition(
        {
            "resource": "Patient",
            "select": [{"column": [{"path": "id", "name": "pid"}, {"path": "gender", "name": "g"}]}],
        }
    )
    rows = con.execute(SQLGenerator(source_table="resources").generate(view)).fetchall()
    assert len(rows) == report.rows_by_type["Patient"]

    # no credential reached the logs
    assert creds.client_secret not in caplog.text
    assert report.error_report is not None and report.error_report.files


def test_without_credentials_the_test_is_skipped_not_failed() -> None:
    """The guard itself: with the variables absent the marker's condition holds."""
    missing = not (os.environ.get("BCDA_CLIENT_ID") and os.environ.get("BCDA_CLIENT_SECRET"))
    if missing:
        with pytest.raises(BCDAConfigError, match="BCDA_CLIENT_ID"):
            BCDACredentials.from_env(environ={})
    else:
        pytest.skip("credentials are configured; the skip guard does not apply")
