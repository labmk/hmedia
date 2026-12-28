import pytest
from httpx import AsyncClient

from app.database import get_db
from main import app


async def test_health_check(client: AsyncClient):
    response = await client.get("/api/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "healthy"
    assert data["database"] == "healthy"
    assert "version" in data


async def test_readiness_check(client: AsyncClient):
    response = await client.get("/api/ready")
    assert response.status_code == 200
    assert response.json()["status"] == "ready"


async def test_health_reports_503_when_the_database_is_down(client: AsyncClient):
    """TC-HEALTH-003: an unreachable database must make the probe FAIL.

    /health used to return HTTP 200 with `"status": "healthy"` hardcoded, putting
    the database error in a field no probe reads - so the liveness probe could
    not fail however broken the pod was, and the old assertion
    (`data["status"] == "healthy"`) could not fail either.
    """
    class BrokenSession:
        async def execute(self, *_args, **_kwargs):
            raise RuntimeError("database is gone")

    async def broken_db():
        yield BrokenSession()

    previous = app.dependency_overrides.get(get_db)
    app.dependency_overrides[get_db] = broken_db
    try:
        response = await client.get("/api/health")
        assert response.status_code == 503
        assert response.json()["status"] == "unhealthy"

        response = await client.get("/api/ready")
        assert response.status_code == 503
        assert response.json()["status"] == "not ready"
    finally:
        app.dependency_overrides[get_db] = previous
