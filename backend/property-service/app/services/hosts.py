"""Host name and verification status from user-service (POST /api/v1/hosts/get).

Called with a short-lived service token. Any failure (user-service down, timeout,
404, bad body) returns None so /properties/get still succeeds with null fields.
A failure is remembered in memory for host_lookup_failure_ttl_s (30 s): lookups for that host return
None at once instead of waiting for the timeout again on every request.
"""
import logging
import threading
import time
from typing import Optional

import httpx

from app.config import settings
from shared.auth import create_access_token

logger = logging.getLogger("property_service.hosts")


class HostDirectory:
    _lock = threading.Lock()
    _token: Optional[str] = None
    _token_at = 0.0
    _TOKEN_REUSE_S = 20 * 60  # tokens live 30 minutes
    _failed: dict[int, float] = {}   # host_id -> time.monotonic() of the last failed lookup

    def _service_token(self) -> str:
        with HostDirectory._lock:
            if HostDirectory._token is None or time.time() - HostDirectory._token_at > self._TOKEN_REUSE_S:
                HostDirectory._token = create_access_token(settings.service_name, "service")
                HostDirectory._token_at = time.time()
            return HostDirectory._token

    def lookup(self, host_id: int, trace_id: Optional[str] = None) -> Optional[dict]:
        failed_at = HostDirectory._failed.get(host_id)
        if failed_at is not None and time.monotonic() - failed_at < settings.host_lookup_failure_ttl_s:
            return None
        found = self._fetch(host_id, trace_id)
        if found is None:
            HostDirectory._failed[host_id] = time.monotonic()
        else:
            HostDirectory._failed.pop(host_id, None)
        return found

    def _fetch(self, host_id: int, trace_id: Optional[str]) -> Optional[dict]:
        headers = {"Authorization": f"Bearer {self._service_token()}"}
        if trace_id:
            headers["X-Trace-ID"] = trace_id
        try:
            r = httpx.post(f"{settings.user_service_url.rstrip('/')}/api/v1/hosts/get",
                           json={"host_id": host_id}, headers=headers, timeout=settings.user_service_timeout_s)
            if r.status_code != 200:
                logger.warning("host_lookup_failed host_id=%s status=%s", host_id, r.status_code)
                return None
            data = r.json()["data"]
            return {"host_id": host_id, "name": data.get("name"),
                    "verification_status": data.get("verification_status")}
        except Exception as exc:  # noqa: BLE001 - user-service unavailable
            logger.warning("host_lookup_unavailable host_id=%s error=%s", host_id, exc)
            return None


_directory = HostDirectory()


def get_host_directory() -> HostDirectory:
    """FastAPI dependency. Tests override it."""
    return _directory
