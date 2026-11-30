"""Search route (API doc 7.2). Validation failures are reported as 422 INVALID_FILTER."""
from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy.orm import Session

from app.cache.redis_cache import PropertyCache, get_cache
from app.database.session import get_session
from app.routes.filter_route import InvalidFilterRoute
from app.routes.openapi_docs import AUTH, X_CACHE, errors, ok_doc
from app.routes.openapi_docs import ROLE_FORBIDDEN
from app.schemas.listings import ByHostIn, ByHostOut
from app.schemas.search import SearchIn, SearchOut
from app.services import listings
from app.services import search as svc
from shared.auth import CurrentUser, get_current_user, require_role
from shared.responses import Envelope, ok

router = APIRouter(prefix="/properties", tags=["search"], route_class=InvalidFilterRoute)

INVALID_FILTER = (422, "INVALID_FILTER", "One or more filters are invalid.",
                  {"price_max": "price_max must be greater than or equal to price_min."})
TOO_LONG = (400, "DATE_RANGE_TOO_LONG", "The date range can be at most 365 days.",
            {"check_out": "At most 365 days after check_in."})


@router.post(
    "/search", summary="Search and filter active listings",
    description=(
        "Any signed-in user. All filters combine with AND: `location` = city (case-insensitive), `q` keyword on "
        "title/description, `check_in`+`check_out` (excludes listings with any overlapping blocked/held/booked "
        "block; check_in today or later; at most 365 days), `guests` <= capacity, `price_min`/`price_max` on "
        "nightly_price, `property_types`, every listed amenity present, `min_rating`. Only active listings. "
        "`sort`: relevance (rating desc, review_count desc), price_asc, price_desc, rating. "
        "`search_strategy`: `indexed` (composite indexes, q via LIKE), `fulltext` (q via MATCH ... AGAINST in "
        "natural language mode), `cached` (indexed + Redis `search:{epoch}:{sha256}` for 300 s, default). "
        "`X-Cache`: HIT/MISS for cached; BYPASS when Redis is unavailable or the strategy does not use the cache."),
    responses={**ok_doc(Envelope[SearchOut], headers=X_CACHE), **errors(*AUTH, TOO_LONG, INVALID_FILTER)},
)
def search(body: SearchIn, request: Request, response: Response, db: Session = Depends(get_session),
           cache: PropertyCache = Depends(get_cache), user: CurrentUser = Depends(get_current_user)):
    page, cache_status = svc.search(db, cache, body)
    response.headers["X-Cache"] = cache_status
    return ok(page, request)


@router.post(
    "/byHost", summary="Search and filter the signed-in host's own listings",
    description=(
        "Host only; always scoped to the host_id in the token. Includes draft and inactive listings, excludes "
        "deleted ones. Filters: `q` (title/description), `status[]`, `city` (case-insensitive). "
        "`upcoming_booked_nights` counts booked nights from today on. Newest change first. Not cached."),
    responses={**ok_doc(Envelope[ByHostOut]),
               **errors(*AUTH, ROLE_FORBIDDEN, (422, "INVALID_FILTER", "One or more filters are invalid.",
                                                {"status.0": "Input should be 'draft', 'active' or 'inactive'"}))},
)
def by_host(body: ByHostIn, request: Request, db: Session = Depends(get_session),
            user: CurrentUser = Depends(require_role("host"))):
    return ok(listings.by_host(db, user, body), request)
