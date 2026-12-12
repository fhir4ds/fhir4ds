"""``Patient/{id}/$summary``: compose an International Patient Summary.

The IPS IG defines two ways to obtain a document. This is the first: an instance-level
operation on ``Patient`` that answers with an IPS document Bundle
(``hl7.fhir.uv.ips#2.0.1``, "Generation and Data Inclusion"). It composes the summary from the
resources this server already holds for that patient and does not persist it: the IG says the
operation "would not necessarily create a persisted IPS instance".

What does the work is the library in :mod:`fhir4ds.viewdef.ips_summary` — CQL decides section
membership and a SQLQuery assembles the document. This module is the HTTP edge: it reads the
operation's parameters, holds the connection lock while the document is composed, and turns the
library's typed errors into ``OperationOutcome`` responses.

The IG's operation has two inputs (``identifier``, ``profile``). ``identifier`` selects the
patient at type level, which this server does not offer: the patient is the resource in the
path. ``periodStart`` and ``periodEnd`` are THIS PROJECT'S EXTENSION (the IG's operation has no
period); they bound the event-dated sections and never remove a current problem, an allergy, a
medication, or a resource with no date.
"""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Body, Request
from starlette.responses import Response

from fhir4ds.cql.fhir_server.parameters import dumps_fhir_json
from fhir4ds.viewdef.ips_summary import (
    DEFAULT_LANGUAGE,
    DEFAULT_TITLE,
    IPSSummaryError,
    compose,
    load_ips_valuesets,
)

from ..config import context_for
from ..errors import not_found, unprocessable
from ..metadata import cap_operation
from ..parameters import ParametersBag, ParameterSpec

logger = logging.getLogger(__name__)

#: Resource the operation is defined on.
RESOURCE = "Patient"

#: Operation name advertised in the CapabilityStatement.
SUMMARY_OPERATION = "summary"

#: The IG's own OperationDefinition.
SUMMARY_DEFINITION = "http://hl7.org/fhir/uv/ips/OperationDefinition/summary"

FHIR_JSON = "application/fhir+json"

_PERIOD_DOC = (
    "fhir4ds extension (the IG's operation has no period): an inclusive ISO date bounding "
    "the sections that describe an event - immunizations, results, procedures, vital signs, "
    "social history, pregnancy. It never removes a current problem, an allergy, a medication, "
    "or a resource that carries no date."
)

SUMMARY_PARAMETERS: tuple[ParameterSpec, ...] = (
    ParameterSpec("periodStart", "date", documentation=_PERIOD_DOC),
    ParameterSpec("periodEnd", "date", documentation=_PERIOD_DOC),
    ParameterSpec("language", "string", documentation="Composition.language."),
    ParameterSpec("title", "string", documentation="Composition.title."),
)

_OPERATION_DOC = (
    "Compose an International Patient Summary (IPS 2.0.1) for this patient from the "
    "resources this server holds, and return it as a document Bundle. Nothing is persisted."
)

router = APIRouter(tags=["ips"])


def _text(bag: ParametersBag, spec: ParameterSpec) -> str | None:
    return bag.text(spec)


def patient_summary(
    patient_id: str, request: Request, body: Any | None = Body(default=None)
) -> Response:
    """Compose the summary for the patient named in the path."""
    context = context_for(request)
    bag = ParametersBag.from_body(body).merge_query(request.query_params, SUMMARY_PARAMETERS)
    bag.validate(SUMMARY_PARAMETERS)
    # Read every parameter before looking for the patient: a malformed parameter is the
    # caller's mistake (400) regardless of whether the patient exists.
    period_start = _text(bag, SUMMARY_PARAMETERS[0])
    period_end = _text(bag, SUMMARY_PARAMETERS[1])
    language = _text(bag, SUMMARY_PARAMETERS[2]) or DEFAULT_LANGUAGE
    title = _text(bag, SUMMARY_PARAMETERS[3]) or DEFAULT_TITLE

    def build() -> Response:
        patient_row = context.connection.execute(
            "SELECT COALESCE(patient_ref, id) FROM resources "
            "WHERE resourceType = 'Patient' AND id = ? LIMIT 1",
            [patient_id],
        ).fetchone()
        if patient_row is None or patient_row[0] is None:
            raise not_found(f"{RESOURCE}/{patient_id} not found")
        resolved_patient_id = patient_row[0]
        # The grouping library checks one ValueSet; an unseeded membership cache answers
        # "false" for every code, silently. Loading is idempotent.
        load_ips_valuesets(context.connection)
        try:
            summary = compose(
                context.connection,
                patient_id=resolved_patient_id,
                period_start=period_start,
                period_end=period_end,
                language=language,
                title=title,
            )[0]
        except IPSSummaryError as exc:
            raise unprocessable(str(exc)) from exc
        return Response(content=dumps_fhir_json(summary.bundle), media_type=FHIR_JSON)

    # Composing writes a scratch table on the server's one connection: it has to hold
    # the lock, like every other use of that connection.
    return context.run_locked(build)


router.add_api_route(
    f"/{RESOURCE}/{{patient_id}}/${SUMMARY_OPERATION}",
    patient_summary,
    methods=["POST"],
    summary="Compose an International Patient Summary ($summary)",
    response_class=Response,
)


# The capability declaration is attached to the endpoint (not stacked as a decorator on
# ``patient_summary``) so the function keeps a plain signature for its own tests.
cap_operation(
    operation=SUMMARY_OPERATION,
    definition=SUMMARY_DEFINITION,
    scope="instance",
    resource=RESOURCE,
    parameters=SUMMARY_PARAMETERS,
    documentation=_OPERATION_DOC,
)(patient_summary)

__all__ = ["router", "RESOURCE", "SUMMARY_OPERATION", "SUMMARY_DEFINITION", "SUMMARY_PARAMETERS"]
