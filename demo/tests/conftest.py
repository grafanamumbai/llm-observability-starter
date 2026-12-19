import pytest
from fastapi.testclient import TestClient

from demo.server import app


@pytest.fixture
def client():
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture(autouse=True)
def reset_chaos(client):
    """Ensure each test starts without an active chaos profile."""
    client.post("/admin/chaos", json={"profile": None})
    yield
    client.post("/admin/chaos", json={"profile": None})
