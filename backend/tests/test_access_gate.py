"""Bearer-token gate on the officer API, and database-URL normalisation."""

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings, settings
from app.core.database import get_db
from app.main import app

from .scenario import make_claim, seed_policies

TOKEN = "correct-horse-battery-staple"


@pytest.fixture()
def client(db_session, monkeypatch):
    seed_policies(db_session)

    def override_db():
        yield db_session

    app.dependency_overrides[get_db] = override_db
    monkeypatch.setattr(settings, "access_token", TOKEN)
    monkeypatch.setattr(settings, "protect_eval", False)
    try:
        yield TestClient(app)
    finally:
        app.dependency_overrides.clear()


def bearer(value):
    return {"Authorization": f"Bearer {value}"}


def test_officer_api_requires_the_token(client):
    response = client.get("/api/v1/claims")
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert "claim" not in response.text.lower()


@pytest.mark.parametrize("headers", [
    {}, bearer("wrong"), bearer(""), bearer(TOKEN + "x"), bearer(TOKEN[:-1]),
    {"Authorization": TOKEN}, {"Authorization": f"Basic {TOKEN}"}, {"X-Access-Token": TOKEN},
])
def test_wrong_or_malformed_credentials_are_refused(client, headers):
    assert client.get("/api/v1/claims", headers=headers).status_code == 401


def test_the_right_token_is_accepted(client):
    assert client.get("/api/v1/claims", headers=bearer(TOKEN)).status_code == 200
    assert client.get("/api/v1/claims", headers={"authorization": f"bearer {TOKEN}"}).status_code == 200


def test_every_state_changing_route_is_gated(client):
    claim = make_claim(client.app.dependency_overrides[get_db]().__next__())
    for method, path, body in (
        ("post", "adjudicate", None),
        ("post", "submit", {"submitted_by": "x"}),
        ("post", "review", {"officer": "x", "decision": "REJECT", "payable_amount": "0", "reason": "abc"}),
    ):
        response = getattr(client, method)(f"/api/v1/claims/{claim.id}/{path}", json=body)
        assert response.status_code == 401, path


def test_public_paths_stay_public(client):
    assert client.get("/health").status_code == 200
    assert client.get("/").status_code == 200
    assert client.get("/workbench/").status_code == 200
    assert client.get("/workbench/app.js").status_code == 200
    assert client.get("/openapi.json").status_code == 200


def test_eval_hook_is_open_unless_protection_is_switched_on(client, monkeypatch):
    # Not gated: the response is a validation error (422), not 401.
    assert client.post("/api/eval/claims", json={}).status_code == 422

    monkeypatch.setattr(settings, "protect_eval", True)
    assert client.post("/api/eval/claims", json={}).status_code == 401
    assert client.get("/api/eval/claims/X").status_code == 401


def test_without_a_configured_token_the_api_is_open(db_session, monkeypatch):
    def override_db():
        yield db_session

    app.dependency_overrides[get_db] = override_db
    monkeypatch.setattr(settings, "access_token", None)
    try:
        assert TestClient(app).get("/api/v1/claims").status_code == 200
    finally:
        app.dependency_overrides.clear()


@pytest.mark.parametrize("given,expected", [
    ("postgres://u:p@h:5432/db", "postgresql+psycopg://u:p@h:5432/db"),
    ("postgresql://u:p@h:5432/db", "postgresql+psycopg://u:p@h:5432/db"),
    ("postgresql+psycopg://u:p@h/db", "postgresql+psycopg://u:p@h/db"),
    ("sqlite+pysqlite://", "sqlite+pysqlite://"),
])
def test_database_urls_from_hosting_platforms_are_normalised(given, expected):
    values = Settings(database_url=given, soap_base_url="x", soap_username="x", soap_password="x")
    assert values.database_url == expected


def test_a_blank_token_means_unset():
    values = Settings(database_url="sqlite://", soap_base_url="x", soap_username="x",
                      soap_password="x", access_token="")
    assert values.access_token is None
