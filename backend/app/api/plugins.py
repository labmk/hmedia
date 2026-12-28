from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from typing import List

from app.models import User
from app.plugins import plugin_manager
from app.api.auth import get_current_active_user

router = APIRouter()


class PluginResponse(BaseModel):
    name: str
    version: str
    description: str
    enabled: bool
    
    class Config:
        from_attributes = True


# No `PUT /{plugin_name}/config` since 7.11.0. It wrote a `plugin_configs` row that nothing read
# (the plugin loads telegram.json and the app's own token, app/pluginvalues.py), so it looked like a
# way to configure a plugin and configured nothing; a household setting is declared in the
# document and set in HMC .


# No `GET /{plugin_name}` and no `POST /{plugin_name}/reload` since HMC#557: they were the
# Administration page's, and the app has none (the Telegram bot's state is HMC's menu node,
# app/api/menu.py `telegram`). A plugin loads at start, and HMC restarts the app.


@router.get("/", response_model=List[PluginResponse])
async def list_plugins(current_user: User = Depends(get_current_active_user)):
    """List all loaded plugins"""
    plugins = plugin_manager.list_plugins()
    return plugins


@router.get("/{plugin_name}/status")
async def get_plugin_status(
    plugin_name: str,
    current_user: User = Depends(get_current_active_user)
):
    """Get plugin status"""
    plugin = plugin_manager.get_plugin(plugin_name)
    if not plugin:
        raise HTTPException(status_code=404, detail="Plugin not found")
    
    return {
        "name": plugin.name,
        "loaded": True,
        "version": plugin.version
    }