"""FastAPI entry point for the Property & Search Service.

Run locally from the repository root:
    ./scripts/start-service.sh property-service
Swagger UI: http://localhost:8111/docs
"""
import asyncio
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.cache.invalidation import flush_on_startup
from app.cache.redis_cache import get_cache
from app.config import settings
from app.realtime.hub import hub
from app.realtime.notifier import Notifier
from app.routes import availability, health, media, properties, saved, search, ws
from app.services.rate_limit import enforce_rate_limit
from shared.errors import register_exception_handlers

@asynccontextmanager
async def lifespan(_app: FastAPI):
    hub.loop = asyncio.get_running_loop()
    # Entries left from before this start (e.g. writes made while Redis was down) must not be served.
    flush_on_startup(_app.dependency_overrides.get(get_cache, get_cache)())
    notifier = Notifier()
    if settings.ws_notifier:
        notifier.start()
    yield
    notifier.shutdown()


app = FastAPI(
    lifespan=lifespan,
    title=settings.service_title,
    description=f"{settings.service_description} (Owner: {settings.service_owner})",
    version="0.1.0",
    docs_url="/docs",
    redoc_url="/redoc",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origin_list,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Cache", "X-Trace-ID", "X-Request-ID"],
)

register_exception_handlers(app)

# Every /api/v1 route is rate limited per user (API doc 2.6); media, health and WebSocket routes are not.
LIMITED = [Depends(enforce_rate_limit)]
app.include_router(health.router)
app.include_router(properties.router, prefix="/api/v1", dependencies=LIMITED)
app.include_router(search.router, prefix="/api/v1", dependencies=LIMITED)
app.include_router(saved.router, prefix="/api/v1", dependencies=LIMITED)
app.include_router(availability.router, prefix="/api/v1", dependencies=LIMITED)
app.include_router(media.router)
app.include_router(ws.router)
