"""Runs against the real Compose database: make up && make test-int."""

import pytest
from fastapi.testclient import TestClient

from ada_llm.main import create_app

pytestmark = pytest.mark.integration


def test_readyz_against_real_database():
    response = TestClient(create_app()).get("/readyz")
    body = response.json()
    assert response.status_code == 200, body
    assert body["database"]["pgvector"]
