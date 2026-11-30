"""Configuration for the Property & Search Service.

Values come from environment variables or the repository-root .env file
(see shared/config.py). Never hardcode credentials here.
"""
from pathlib import Path

from pydantic import Field

from shared.config import InfraSettings

SERVICE_DIR = Path(__file__).resolve().parents[1]


class Settings(InfraSettings):
    service_name: str = "property-service"
    service_title: str = "Property & Search Service"
    service_description: str = "Property listings, availability, saved homes and search."
    service_owner: str = "Sanjana Reddy Katham"
    port: int = Field(default=8111, validation_alias="PROPERTY_SERVICE_PORT")

    # External systems this service is expected to use. Only probed by
    # GET /health/dependencies, never by GET /health.
    dependencies: tuple[str, ...] = ('mysql', 'redis', 'kafka')

    # user-service base URL, used for host name / verification_status in /properties/get.
    user_service_url: str = Field(default="http://localhost:8101", validation_alias="USER_SERVICE_URL")
    user_service_timeout_s: float = 1.0
    # A failed host lookup is not retried for this long (a hung user-service would slow every detail read).
    host_lookup_failure_ttl_s: float = 30.0

    # Photo pool served under /media/properties/... (env PROPERTY_MEDIA_POOL).
    media_pool_dir: str = Field(default=str(SERVICE_DIR / "media" / "pool"), validation_alias="PROPERTY_MEDIA_POOL")

    # Start the property-ws-notifier consumer inside the API process (env PROPERTY_WS_NOTIFIER=0 to disable).
    ws_notifier: bool = Field(default=True, validation_alias="PROPERTY_WS_NOTIFIER")

    # API doc 2.6: requests per minute per user on /api/v1 routes; 0 disables (load experiments).
    rate_limit_per_minute: int = Field(default=100, ge=0, validation_alias="PROPERTY_RATE_LIMIT_PER_MINUTE")

    # Redis TTLs (API doc sections 7 and 13).
    detail_cache_ttl_s: int = 600
    search_cache_ttl_s: int = 300
    availability_cache_ttl_s: int = 300


settings = Settings()
