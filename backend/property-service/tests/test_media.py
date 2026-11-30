"""GET /media/properties/{property_id}/{position}.jpg"""
from pathlib import Path

from .conftest import POOL_DIR

JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00test-bytes\xff\xd9"


def test_photo_served_without_auth_with_cache_control(client, make_property):
    (Path(POOL_DIR) / "cabin_05.jpg").write_bytes(JPEG)
    pid = make_property(photos=["cabin_05.jpg"])
    r = client.get(f"/media/properties/{pid}/1.jpg")
    assert r.status_code == 200
    assert r.headers["content-type"] == "image/jpeg"
    assert "max-age" in r.headers["cache-control"]
    assert r.content == JPEG


def test_missing_position_404(client, make_property):
    (Path(POOL_DIR) / "cabin_05.jpg").write_bytes(JPEG)
    pid = make_property(photos=["cabin_05.jpg"])
    r = client.get(f"/media/properties/{pid}/2.jpg")
    assert r.status_code == 404 and r.json()["error"]["code"] == "PHOTO_NOT_FOUND"


def test_deleted_listing_photo_404(client, make_property):
    (Path(POOL_DIR) / "cabin_05.jpg").write_bytes(JPEG)
    pid = make_property(photos=["cabin_05.jpg"], status="deleted")
    assert client.get(f"/media/properties/{pid}/1.jpg").status_code == 404


def test_file_missing_from_pool_404(client, make_property):
    pid = make_property(photos=["cabin_08.jpg"])
    assert not (Path(POOL_DIR) / "cabin_08.jpg").exists()
    assert client.get(f"/media/properties/{pid}/1.jpg").status_code == 404


def test_unknown_property_404(client):
    assert client.get("/media/properties/999999999/1.jpg").status_code == 404


def test_head_request_supported(client, make_property):
    (Path(POOL_DIR) / "cabin_05.jpg").write_bytes(JPEG)
    pid = make_property(photos=["cabin_05.jpg"])
    r = client.head(f"/media/properties/{pid}/1.jpg")
    assert r.status_code == 200 and r.headers["content-type"] == "image/jpeg"
    assert int(r.headers["content-length"]) == len(JPEG)
