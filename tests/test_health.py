import pytest
from fastapi.testclient import TestClient

from ada_llm.api.health import database_status
from ada_llm.db import DatabaseStatus
from ada_llm.main import create_app


def client_with_db(status: DatabaseStatus) -> TestClient:
    app = create_app()
    app.dependency_overrides[database_status] = lambda: status
    return TestClient(app)


def test_healthz_reports_version():
    response = TestClient(create_app()).get("/healthz")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"
    assert response.json()["version"]


def test_readyz_ready_when_pgvector_installed():
    response = client_with_db(DatabaseStatus(reachable=True, pgvector="0.8.0")).get("/readyz")
    assert response.status_code == 200
    assert response.json()["status"] == "ready"


@pytest.mark.parametrize(
    "status",
    [
        DatabaseStatus(reachable=False, error="OperationalError"),
        DatabaseStatus(reachable=True, pgvector=None),
    ],
)
def test_readyz_503_when_database_unusable(status: DatabaseStatus):
    response = client_with_db(status).get("/readyz")
    assert response.status_code == 503
    assert response.json()["status"] == "not_ready"
