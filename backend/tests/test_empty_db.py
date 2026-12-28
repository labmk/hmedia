import io
import pytest
from httpx import AsyncClient


async def test_random_meme_empty_db(client: AsyncClient, auth_token: str):
    """TC-EMPTY-001: Random meme on empty DB should return message, not 404"""
    response = await client.get(
        "/api/memes/random",
        headers={"Authorization": f"Bearer {auth_token}"}
    )
    assert response.status_code == 200
    data = response.json()
    assert data["id"] is None
    assert "message" in data
    assert "No memes" in data["message"]


async def test_list_memes_empty_db(client: AsyncClient, auth_token: str):
    """TC-EMPTY-002: List memes on empty DB should return an empty page.

    An empty list AND no cursor: a cursor offered over nothing is a client that
    asks for page 2 of an empty archive forever.
    """
    response = await client.get(
        "/api/memes/",
        headers={"Authorization": f"Bearer {auth_token}"}
    )
    assert response.status_code == 200
    assert response.json() == {"memes": [], "next_cursor": None}


async def test_search_empty_db(client: AsyncClient, auth_token: str):
    """TC-EMPTY-003: Search on empty DB should return empty list"""
    response = await client.get(
        "/api/search/",
        headers={"Authorization": f"Bearer {auth_token}"},
        params={"q": "test"}
    )
    assert response.status_code == 200
    assert response.json() == []


async def test_timeline_empty_db(client: AsyncClient, auth_token: str):
    """TC-EMPTY-004: Timeline on empty DB should return empty list"""
    response = await client.get(
        "/api/memes/",
        headers={"Authorization": f"Bearer {auth_token}"},
        params={"sort_by": "uploaded_at", "order": "desc"}
    )
    assert response.status_code == 200
    assert response.json() == {"memes": [], "next_cursor": None}
