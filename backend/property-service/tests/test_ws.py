"""WS /ws/properties/{property_id}/availability (API doc 7.4)."""
import uuid

import pytest
from starlette.websockets import WebSocketDisconnect

from app.kafka import events
from app.realtime.hub import hub

from .conftest import OTHER_HOST, TEST_GUEST, TEST_HOST, token


def ws_url(pid, role="guest", uid=TEST_GUEST, tok=None):
    t = tok if tok is not None else token(role, uid)["Authorization"].split()[1]
    return f"/ws/properties/{pid}/availability?token={t}"


def test_push_availability_changed(client, make_property):
    pid = make_property()
    with client.websocket_connect(ws_url(pid)) as ws:
        assert hub.viewer_count(pid) == 1
        env = events.availability_updated(property_id=pid, availability_version=9, cause="booking_pending",
                                          ranges=[{"start_date": "2026-12-18", "end_date": "2026-12-20"}],
                                          actor_id="service:property-service", trace_id=str(uuid.uuid4()),
                                          reservation_id=str(uuid.uuid4()))
        hub.push_from_thread(env)
        msg = ws.receive_json()
    assert msg == {"type": "availability_changed", "property_id": pid, "availability_version": 9,
                   "unavailable_ranges": [{"start_date": "2026-12-18", "end_date": "2026-12-20",
                                           "status": "unavailable"}],
                   "trace_id": env.trace_id, "event_timestamp": msg["event_timestamp"]}
    assert msg["event_timestamp"].endswith("Z")
    assert hub.viewer_count(pid) == 0                         # removed on disconnect


def test_only_viewers_of_that_property_receive(client, make_property):
    a, b = make_property(), make_property()
    with client.websocket_connect(ws_url(a)) as wa, client.websocket_connect(ws_url(b)) as wb:
        for pid, ver in ((b, 3), (a, 7)):
            hub.push_from_thread(events.availability_updated(
                property_id=pid, availability_version=ver, cause="host_update", ranges=[],
                actor_id="host:9001", trace_id=str(uuid.uuid4())))
        assert wa.receive_json()["availability_version"] == 7
        assert wb.receive_json()["availability_version"] == 3


@pytest.mark.parametrize("tok", ["", "not-a-jwt"])
def test_invalid_token_closes_4401(client, make_property, tok):
    pid = make_property()
    with client.websocket_connect(ws_url(pid, tok=tok)) as ws:
        with pytest.raises(WebSocketDisconnect) as exc:
            ws.receive_json()
    assert exc.value.code == 4401


def test_unknown_or_hidden_property_closes_4404(client, make_property):
    hidden = make_property(status="draft")
    for url in (ws_url(999999999), ws_url(make_property(status="deleted")), ws_url(hidden),
                ws_url(hidden, "host", OTHER_HOST)):
        with client.websocket_connect(url) as ws:
            with pytest.raises(WebSocketDisconnect) as exc:
                ws.receive_json()
        assert exc.value.code == 4404
    with client.websocket_connect(ws_url(hidden, "host", TEST_HOST)):
        assert hub.viewer_count(hidden) == 1                  # owner may watch a draft
