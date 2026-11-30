"""Client and service event ingest (API design section 11.1)."""
from fastapi import APIRouter, Depends, Request

from app.routes.analytics import get_store
from app.routes.docs import AUTH, VALIDATION, errors
from app.schemas.analytics import IngestRequest, IngestResult
from app.services.ingest import ingest_batch
from shared.auth import CurrentUser, get_current_user
from shared.responses import Envelope, ok

router = APIRouter(tags=["events"])


@router.post(
    "/events/ingest", status_code=202, response_model=Envelope[IngestResult],
    summary="Ingest client UI events or service log events",
    description="Up to 100 envelopes per call. Invalid events are listed in rejections and the valid ones are "
                "still stored. Duplicate idempotency_key values are ignored and counted as accepted. "
                "Guest, host and admin tokens may send only ui.* events, and actor_id must match the token. "
                "A service token may send domain events and log.* service logs. Browser batches should flush "
                "every 10 seconds or 20 events.",
    responses=errors(*AUTH, VALIDATION, (413, "BATCH_TOO_LARGE", "A batch can contain at most 100 events.",
                                          {"events": "At most 100 events per call."})),
)
def ingest(body: IngestRequest, request: Request, user: CurrentUser = Depends(get_current_user), store=Depends(get_store)):
    return ok(ingest_batch(store, user, body.events), request)
