"""Listing photos: GET /media/properties/{property_id}/{position}.jpg (no auth: <img> tags cannot send tokens).

The file served is the pool image named by property_photos.file_key.
"""
import re
from pathlib import Path

from fastapi import APIRouter, Depends
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.config import settings
from app.database.session import get_session
from app.repositories import properties as repo
from shared.errors import AppError

router = APIRouter(tags=["media"])

FILE_KEY_RE = re.compile(r"^[a-z_]+_\d{2}\.jpg$")
CACHE_CONTROL = "public, max-age=86400"


def _not_found() -> AppError:
    return AppError(404, "PHOTO_NOT_FOUND", "Photo not found.")


@router.head("/media/properties/{property_id}/{position}.jpg", include_in_schema=False)
@router.get(
    "/media/properties/{property_id}/{position}.jpg", operation_id="get_listing_photo",
    summary="Listing photo (JPEG)",
    description="Public, so browser <img> tags can load it. 404 when the photo does not exist or the listing is deleted.",
    response_class=FileResponse,
    responses={200: {"content": {"image/jpeg": {}}, "description": "JPEG image"},
               404: {"description": "No such photo or the listing is deleted"}},
)
def get_photo(property_id: int, position: int, db: Session = Depends(get_session)):
    file_key = repo.get_photo_file(db, property_id, position)
    if file_key is None or not FILE_KEY_RE.match(file_key):
        raise _not_found()
    pool = Path(settings.media_pool_dir).resolve()
    path = (pool / file_key).resolve()
    if path.parent != pool or not path.is_file():
        raise _not_found()
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": CACHE_CONTROL})


POOL_KEY_RE = re.compile(r"^(apartment|house|condo|cabin|private_room|shared_room)_\d{2}\.jpg$")


@router.get(
    "/media/pool/{file_key}", operation_id="get_pool_photo", summary="Photo pool image (JPEG)",
    description="Public. Lets the listing editor preview pool photos (`<property_type>_<nn>.jpg`) before "
                "attaching them with /properties/create or /properties/update.",
    response_class=FileResponse,
    responses={200: {"content": {"image/jpeg": {}}, "description": "JPEG image"}, 404: {"description": "Unknown file"}},
)
def get_pool_photo(file_key: str):
    if not POOL_KEY_RE.match(file_key):
        raise _not_found()
    pool = Path(settings.media_pool_dir).resolve()
    path = (pool / file_key).resolve()
    if path.parent != pool or not path.is_file():
        raise _not_found()
    return FileResponse(path, media_type="image/jpeg", headers={"Cache-Control": CACHE_CONTROL})
