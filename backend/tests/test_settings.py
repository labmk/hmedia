import pytest
from httpx import AsyncClient


async def test_there_is_no_admin_settings_view(client: AsyncClient, admin_token: str):
    """`/api/settings/admin` (the database URL and storage paths, for the Administration page) went
    with that page (HMC#557): an admin's token finds nothing there."""
    response = await client.get(
        "/api/settings/admin",
        headers={"Authorization": f"Bearer {admin_token}"}
    )
    assert response.status_code == 404


async def test_get_settings_non_admin(client: AsyncClient, auth_token: str):
    """TC-SETTINGS-002: a signed-in user gets the client-facing settings only."""
    response = await client.get(
        "/api/settings/",
        headers={"Authorization": f"Bearer {auth_token}"}
    )
    assert response.status_code == 200
    data = response.json()
    assert "app_name" in data
    assert "max_file_size" in data
    assert "database_url" not in data


async def test_get_settings_no_auth(client: AsyncClient):
    """TC-SETTINGS-003: Cannot get settings without auth"""
    response = await client.get("/api/settings/")
    assert response.status_code == 401


async def test_settings_cannot_be_written_over_the_api(
        client: AsyncClient, admin_token: str):
    """TC-SETTINGS-004/005, replacing "an admin can update settings" (5.6.0).

    `PUT /api/settings/` assigned onto the process-global settings object -
    process-local, lost on restart, invisible in the database, and called by
    no control in this app. It is the same fault as the environment variables
    hmedia#102 is about, facing a third way: a second writer for a setting,
    invisible from the place that owns it.

    405 rather than 404, because the path still serves a GET - and that is the
    assertion worth making, since deleting the router by mistake would give a
    404 here and look like a pass.
    """
    r = await client.put("/api/settings/",
                         headers={"Authorization": f"Bearer {admin_token}"},
                         json={"debug": True})
    assert r.status_code == 405, r.text
    assert (await client.get(
        "/api/settings/",
        headers={"Authorization": f"Bearer {admin_token}"})).status_code == 200


async def test_get_stats(client: AsyncClient, admin_token: str):
    """TC-SETTINGS-006: Get system stats"""
    response = await client.get(
        "/api/settings/stats",
        headers={"Authorization": f"Bearer {admin_token}"}
    )
    assert response.status_code == 200
    data = response.json()
    assert "meme_count" in data
    assert "user_count" in data