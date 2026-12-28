import pytest
from httpx import AsyncClient


async def test_search_no_query(client: AsyncClient, auth_token: str):
    response = await client.get(
        "/api/search/",
        headers={"Authorization": f"Bearer {auth_token}"}
    )
    assert response.status_code == 422  # Validation error

