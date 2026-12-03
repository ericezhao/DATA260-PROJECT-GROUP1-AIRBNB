"""FastAPI entry point for the Booking & Reservations Service.

Run locally from the repository root:
    ./scripts/start-service.sh booking-service
Swagger UI: http://localhost:8121/docs
"""
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.config import settings
from app.kafka.notifications import NotificationHub
from app.routes import booking_socket, bookings, health
from shared.errors import register_exception_handlers


@asynccontextmanager
async def lifespan(app: FastAPI):
    hub = NotificationHub()
    app.state.booking_notifications = hub
    handshake_logger = logging.getLogger("uvicorn.error")
    redact = booking_socket.BookingSocketLogFilter()
    handshake_logger.addFilter(redact)
    try:
        yield
    finally:
        handshake_logger.removeFilter(redact)
        await hub.close()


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
)

register_exception_handlers(app)

app.include_router(health.router)
app.include_router(bookings.router)
app.include_router(booking_socket.router)
