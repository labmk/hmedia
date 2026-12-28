"""Picking a place, without telling anybody what you are typing.

The whole point of bundling the reference (app/places.py): the old design in
hmtree forwarded what you were typing about where a living relative lives to a
third party, once per pause. This route answers from a file in the image.

It is behind authentication like every other read, and it is 404 rather than
empty when the deployment has no place field - a suggestion box for a field
that does not exist is a control with nothing behind it.
"""
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app import places, profiles
from app.api.auth import get_reader
from app.config import settings
from app.database import get_db
from app.models import User

router = APIRouter()


def _has_place_field() -> bool:
    return any(f.kind == "place" for f in profiles.get(settings.PROFILE).fields)


@router.get("/suggest")
async def suggest(
    q: str = Query(..., min_length=2, max_length=80),
    lang: str = Query("en", max_length=8),
    current_user: User = Depends(get_reader),
    db: AsyncSession = Depends(get_db),
):
    if not _has_place_field() or not places.available():
        raise HTTPException(status_code=404, detail="Not found")
    return {"places": places.suggest(q, lang)}
