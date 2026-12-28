from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select, func
from pydantic import BaseModel
from typing import Optional, List

from app import profiles
from app.config import settings
from app.database import get_db
from app.models import User, UserPreference
from app.api.auth import get_current_active_user

router = APIRouter()


class SettingsResponse(BaseModel):
    """What any signed-in user may see.

    Deliberately excludes database_url (for anything but SQLite it is a
    credential) and the server's filesystem layout. TC-2.8.2 requires a `user`
    to be denied system settings; the previous response handed a plain user the
    DSN, upload_dir, thumbnail_dir, ocr_dir and plugins_dir.
    """
    app_name: str
    version: str
    max_file_size: int
    max_files_per_batch: int = 500
    allowed_extensions: List[str]


@router.get("/", response_model=SettingsResponse)
async def get_settings(current_user: User = Depends(get_current_active_user)):
    """Settings a signed-in user needs to use the app (upload limits, formats)."""
    return SettingsResponse(
        app_name=settings.APP_NAME,
        version=settings.VERSION,
        max_file_size=profiles.max_file_size(settings.PROFILE),
        max_files_per_batch=settings.MAX_FILES_PER_BATCH,
        allowed_extensions=settings.ALLOWED_EXTENSIONS,
    )


# No `GET /api/settings/admin` and no `GET /api/settings/text-recognition` since HMC#557: the
# first answered the Administration page's system card, the second the admin's line on
# Settings. Text recognition's state is a fact in HMC's menu (app/api/menu.py `status`).


# THERE IS NO `PUT /api/settings/` ANY MORE (hmedia#102, 5.6.0).
#
# It wrote onto the process-global `settings` object - its own docstring said
# "these are process-local and do not persist across a restart" - so an admin
# could switch DEBUG, AI_ENABLED or METRICS_ENABLED for one replica until the
# next restart, with nothing in the database to say it had happened and
# nothing on the page to undo it. **No control in this app has ever called
# it**, which is the only reason it never caused an incident.
#
# It is the same fault as the environment variables this issue is about,
# facing the third way: a second writer for a setting, invisible from the
# place that owns it. A setting an admin may change is a row in `app_settings`
# with a control beside it; everything else is deploy-time and is changed by
# editing the manifest and restarting.


@router.get("/stats", response_model=dict)
async def get_stats(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user)
):
    """Get system statistics"""
    from app.models import Meme, User as UserModel

    meme_result = await db.execute(select(func.count(Meme.id)))
    meme_count = meme_result.scalar()
    
    user_result = await db.execute(select(func.count(UserModel.id)))
    user_count = user_result.scalar()
    
    active_user_result = await db.execute(
        select(func.count(UserModel.id)).where(UserModel.is_active == True)
    )
    active_user_count = active_user_result.scalar()
    
    return {
        "meme_count": meme_count,
        "user_count": user_count,
        "active_user_count": active_user_count,
    }


class PreferencesUpdate(BaseModel):
    interface_locale: Optional[str] = None


@router.get("/preferences")
async def get_preferences(
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user)
):
    result = await db.execute(
        select(UserPreference).where(UserPreference.user_id == current_user.id)
    )
    pref = result.scalar_one_or_none()
    
    if not pref:
        return {"interface_locale": "en"}
    
    return {"interface_locale": pref.interface_locale}


@router.put("/preferences")
async def update_preferences(
    prefs: PreferencesUpdate,
    db: AsyncSession = Depends(get_db),
    current_user: User = Depends(get_current_active_user)
):
    result = await db.execute(
        select(UserPreference).where(UserPreference.user_id == current_user.id)
    )
    pref = result.scalar_one_or_none()
    
    if not pref:
        pref = UserPreference(user_id=current_user.id, interface_locale=prefs.interface_locale or "en")
        db.add(pref)
    else:
        if prefs.interface_locale is not None:
            pref.interface_locale = prefs.interface_locale
    
    await db.commit()
    return {"interface_locale": pref.interface_locale}
