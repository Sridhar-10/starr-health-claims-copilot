"""HTTP layer: real routers, in-memory database, fake core system."""

from decimal import Decimal

import pytest
from fastapi.testclient import TestClient

from app.core.database import get_db
from app.core.deps import get_soap_client
from app.main import app
from app.services.soap_client import SOAPClientError

from .scenario import FakeSoap, make_claim, not_found, pdf_with_text, seed_policies


@pytest.fixture()
def env(db_session):
    seed_policies(db_session)
    soap = FakeSoap()

    def override_db():
        yield db_session

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_soap_client] = lambda: soap
    try:
        yield {"client": TestClient(app), "db": db_session, "soap": soap}
    finally:
        app.dependency_overrides.clear()


def url(claim, path):
    return f"/api/v1/claims/{claim.id}/{path}"


def test_routes_are_registered():
    paths = set(app.openapi()["paths"])
    for expected in (
        "/api/v1/claims/{claim_id}/adjudicate", "/api/v1/claims/{claim_id}/adjudication",
        "/api/v1/claims/{claim_id}/adjudications", "/api/v1/claims/{claim_id}/evidence",
        "/api/v1/claims/{claim_id}/fraud-flags", "/api/v1/claims/{claim_id}/audit-log",
        "/api/v1/claims/{claim_id}/review", "/api/v1/claims/{claim_id}/submit",
        "/api/eval/claims", "/api/eval/claims/{claim_id}", "/health",
    ):
        assert expected in paths


def test_adjudicate_then_read_everything_back(env):
    client, claim = env["client"], make_claim(env["db"])

    response = client.post(url(claim, "adjudicate"))
    assert response.status_code == 200, response.text
    body = response.json()["adjudication"]
    assert body["decision"] == "APPROVE" and Decimal(body["payable_amount"]) == Decimal("51300.00")
    assert body["calculation"]["excluded_total"] == "650.00"
    assert body["engine_version"] and any("Clause 1.3" in a for a in body["assumptions"])

    latest = client.get(url(claim, "adjudication")).json()
    assert latest["id"] == body["id"]
    assert len(client.get(url(claim, "adjudications")).json()) == 1

    evidence = client.get(url(claim, "evidence")).json()
    assert {d["document_type"] for d in evidence["documents"]} >= {"bill", "discharge_summary", "member_card"}
    assert evidence["bill"]["parsed"]["reconciliation_status"] == "reconciled"
    assert evidence["fields"]["patient_name"][0]["snippet"]

    assert client.get(url(claim, "fraud-flags")).status_code == 200
    log = client.get(url(claim, "audit-log")).json()
    assert [entry["action"] for entry in log] == ["adjudication.run"]
    assert env["soap"].submissions == []


def test_unknown_claim_is_404_on_every_route(env):
    client = env["client"]
    missing = "00000000-0000-0000-0000-000000000000"
    for method, path, kwargs in (
        ("post", "adjudicate", {}), ("get", "adjudication", {}), ("get", "adjudications", {}),
        ("get", "evidence", {}), ("get", "fraud-flags", {}), ("get", "audit-log", {}),
        ("post", "review", {"json": {"officer": "o", "decision": "REJECT", "payable_amount": "0", "reason": "abc"}}),
        ("post", "submit", {"json": {"submitted_by": "o"}}),
    ):
        response = getattr(client, method)(f"/api/v1/claims/{missing}/{path}", **kwargs)
        assert response.status_code == 404, (method, path)


def test_malformed_ids_are_rejected_by_validation(env):
    assert env["client"].get("/api/v1/claims/not-a-uuid/adjudication").status_code == 422


def test_adjudication_is_404_until_it_has_run(env):
    claim = make_claim(env["db"])
    assert env["client"].get(url(claim, "adjudication")).status_code == 404


def test_core_system_outage_is_a_502_and_the_claim_can_be_retried(env):
    claim = make_claim(env["db"])
    env["soap"].lookup_error = SOAPClientError("SOAP HTTP request failed: timeout")
    assert env["client"].post(url(claim, "adjudicate")).status_code == 502

    env["soap"].lookup_error = None
    assert env["client"].post(url(claim, "adjudicate")).status_code == 200


def test_submit_is_idempotent_and_final(env):
    client, claim = env["client"], make_claim(env["db"])
    client.post(url(claim, "adjudicate"))

    first = client.post(url(claim, "submit"), json={"submitted_by": "officer.a"})
    second = client.post(url(claim, "submit"), json={"submitted_by": "officer.a"})

    assert first.status_code == second.status_code == 200
    assert first.json()["soap_request_id"] == second.json()["soap_request_id"]
    assert first.json()["soap_reference_number"] == "REF-1"
    assert len(env["soap"].submissions) == 1

    # a submitted decision cannot be re-run or changed
    assert client.post(url(claim, "adjudicate")).status_code == 409
    review = client.post(url(claim, "review"), json={
        "officer": "o", "decision": "REJECT", "payable_amount": "0", "reason": "changed my mind"})
    assert review.status_code == 409


def test_submit_before_adjudication_is_a_conflict(env):
    claim = make_claim(env["db"])
    response = env["client"].post(url(claim, "submit"), json={"submitted_by": "o"})
    assert response.status_code == 409 and env["soap"].submissions == []


def test_submit_failure_is_a_502_and_leaves_the_claim_unsubmitted(env):
    client, claim = env["client"], make_claim(env["db"])
    client.post(url(claim, "adjudicate"))
    env["soap"].submit_failures = 1

    assert client.post(url(claim, "submit"), json={"submitted_by": "o"}).status_code == 502
    assert client.post(url(claim, "submit"), json={"submitted_by": "o"}).status_code == 200
    ids = {s["request_id"] for s in env["soap"].submissions}
    assert len(ids) == 1


def test_officer_resolves_a_query_over_http(env):
    client, claim = env["client"], make_claim(env["db"])
    env["soap"].lookup_error = not_found()
    assert client.post(url(claim, "adjudicate")).json()["adjudication"]["decision"] == "QUERY"

    response = client.post(url(claim, "review"), json={
        "officer": "officer.a", "decision": "PARTIAL", "payable_amount": "40000",
        "reason": "policy confirmed by phone"})
    assert response.status_code == 200
    assert response.json()["source"] == "officer"

    log = client.get(url(claim, "audit-log")).json()
    assert log[0]["action"] == "officer.review" and log[0]["actor"] == "officer.a"


@pytest.mark.parametrize("payload", [
    {"officer": "", "decision": "PARTIAL", "payable_amount": "1", "reason": "abc"},
    {"officer": "o", "decision": "MAYBE", "payable_amount": "1", "reason": "abc"},
    {"officer": "o", "decision": "PARTIAL", "payable_amount": "-5", "reason": "abc"},
    {"officer": "o", "decision": "PARTIAL", "payable_amount": "1", "reason": "x"},
    {"officer": "o", "decision": "PARTIAL"},
])
def test_review_payloads_are_validated(env, payload):
    claim = make_claim(env["db"])
    env["client"].post(url(claim, "adjudicate"))
    assert env["client"].post(url(claim, "review"), json=payload).status_code == 422


def test_review_business_rules_surface_as_409(env):
    client, claim = env["client"], make_claim(env["db"])
    client.post(url(claim, "adjudicate"))
    response = client.post(url(claim, "review"), json={
        "officer": "o", "decision": "PARTIAL", "payable_amount": "99999999", "reason": "too much"})
    assert response.status_code == 409 and "exceed" in response.json()["detail"]


def test_existing_claim_and_upload_endpoints_still_behave(env):
    client = env["client"]
    created = client.post("/api/v1/claims", json={"claim_number": "CLM-U", "policy_number": "STH2400074"})
    assert created.status_code == 201
    assert client.post("/api/v1/claims", json={"claim_number": "CLM-U", "policy_number": "x"}).status_code == 409

    claim_id = created.json()["id"]
    ok = client.post(f"/api/v1/claims/{claim_id}/documents",
                     files={"file": ("bill.pdf", pdf_with_text("hello"), "application/pdf")})
    assert ok.status_code == 201

    bad = client.post(f"/api/v1/claims/{claim_id}/documents",
                      files={"file": ("bill.pdf", b"just text", "application/pdf")})
    assert bad.status_code == 415

    listed = client.get(f"/api/v1/claims/{claim_id}/documents").json()
    assert len(listed) == 1


def test_health(env):
    assert env["client"].get("/health").json()["status"] == "healthy"
