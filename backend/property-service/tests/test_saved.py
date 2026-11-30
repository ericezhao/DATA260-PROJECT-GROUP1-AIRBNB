"""save / unsave / saved (API doc 7.3)."""
import pytest
from sqlalchemy import text

from .conftest import OTHER_GUEST, TEST_GUEST, TEST_HOST, token

G, G2, H = token("guest", TEST_GUEST), token("guest", OTHER_GUEST), token("host", TEST_HOST)


def call(client, action, who=G, **b):
    return client.post(f"/api/v1/properties/{action}", json=b, headers=who)


def test_save_201_event_and_is_saved(client, make_property, publisher):
    pid = make_property()
    r = call(client, "save", property_id=pid)
    assert r.status_code == 201
    d = r.json()["data"]
    assert list(d) == ["property_id", "saved_at"] and d["property_id"] == pid and d["saved_at"].endswith("Z")
    [ev] = publisher.of("property.saved")
    assert ev["key"] == str(pid) and ev["env"].payload == {"property_id": pid, "guest_id": TEST_GUEST}
    assert ev["env"].actor_id == f"guest:{TEST_GUEST}"
    assert call(client, "get", property_id=pid).json()["data"]["is_saved"] is True


def test_save_twice_409(client, make_property):
    pid = make_property()
    call(client, "save", property_id=pid)
    r = call(client, "save", property_id=pid)
    assert r.status_code == 409 and r.json()["error"]["code"] == "ALREADY_SAVED"


@pytest.mark.parametrize("status", ["deleted", "draft", "inactive"])
def test_save_not_visible_404(client, make_property, status):
    pid = make_property(status=status)
    r = call(client, "save", property_id=pid)
    assert r.status_code == 404 and r.json()["error"]["code"] == "PROPERTY_NOT_FOUND"
    assert call(client, "save", property_id=999999999).status_code == 404


def test_save_unsave_save_again_events_have_distinct_keys(client, make_property, publisher):
    pid = make_property()
    call(client, "save", property_id=pid)
    assert call(client, "unsave", property_id=pid).status_code == 204
    assert call(client, "save", property_id=pid).status_code == 201
    keys = [e["env"].idempotency_key for e in publisher.events]
    assert len(set(keys)) == 3
    [unsaved] = publisher.of("property.unsaved")
    assert unsaved["env"].payload == {"property_id": pid, "guest_id": TEST_GUEST} and unsaved["key"] == str(pid)


def test_unsave_not_saved_404(client, make_property):
    pid = make_property()
    r = call(client, "unsave", property_id=pid)
    assert r.status_code == 404 and r.json()["error"]["code"] == "SAVED_PROPERTY_NOT_FOUND"


def test_saved_list_newest_first_scoped_omits_deleted(client, make_property, engine):
    a, b, c = make_property(title="First saved"), make_property(title="Second saved"), make_property()
    for pid in (a, b, c):
        assert call(client, "save", property_id=pid).status_code == 201
    call(client, "save", G2, property_id=a)
    with engine.begin() as conn:
        conn.execute(text("UPDATE properties SET status='deleted' WHERE property_id=:p"), {"p": c})
    d = call(client, "saved", page=1, page_size=20).json()["data"]
    assert [i["property_id"] for i in d["items"]] == [b, a] and d["total"] == 2
    assert list(d["items"][0]) == ["property_id", "title", "city", "nightly_price", "rating", "saved_at"]
    assert d["items"][0]["nightly_price"] == "189.00" and d["items"][0]["rating"] == "4.70"
    p2 = call(client, "saved", page=2, page_size=1).json()["data"]
    assert [i["property_id"] for i in p2["items"]] == [a] and p2["total_pages"] == 2


def test_guest_only_and_auth(client, make_property):
    pid = make_property()
    for action in ("save", "unsave", "saved"):
        r = call(client, action, H, property_id=pid) if action != "saved" else call(client, action, H)
        assert r.status_code == 403 and r.json()["error"]["code"] == "ROLE_FORBIDDEN"
        assert client.post(f"/api/v1/properties/{action}", json={}).status_code == 401


def test_save_broker_down_503_nothing_stored(client, make_property, publisher):
    pid = make_property()
    publisher.fail = True
    r = call(client, "save", property_id=pid)
    assert r.status_code == 503 and r.json()["error"]["code"] == "BROKER_UNAVAILABLE"
    publisher.fail = False
    assert call(client, "get", property_id=pid).json()["data"]["is_saved"] is False
