"""/api/eval/claims: enqueue, durable job processing, status payload."""

import asyncio
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.api.eval import get_job_runner
from app.core.database import get_db
from app.main import app
from app.models.claim import Claim
from app.models.job import ProcessingJob
from app.services import eval_service
from app.services.download_service import DownloadedFile, DownloadError
from app.services.soap_client import SOAPClientError

from .helpers import bill_text
from .scenario import CARD, DISCHARGE, STANDARD_LINES, FakeSoap, pdf_with_text, seed_policies

SIGNED = "https://files.example/{name}.pdf?sig=SECRET-TOKEN"
PAYLOAD = {
    "claim_id": "EVAL-1", "policy_number": "STH2400074", "network": True,
    "file_urls": [SIGNED.format(name=n) for n in ("bill", "discharge", "card")],
}

DOCS = {
    "bill": pdf_with_text(bill_text(STANDARD_LINES, room=("Single room", 5000, 6))),
    "discharge": pdf_with_text(DISCHARGE),
    "card": pdf_with_text(CARD),
}


class Downloader:
    """Fake of download_file: serves DOCS by URL name; can be told to fail."""

    def __init__(self, fail=()):
        self.fail = set(fail)
        self.requested = []

    async def __call__(self, url, *, index=1, client=None):
        self.requested.append(url)
        name = url.split("/")[-1].split(".")[0]
        if name in self.fail:
            raise DownloadError(f"Remote server answered 404 ({url.split('?')[0]})")
        content = DOCS.get(name, b"this is not a document")
        return DownloadedFile(filename=f"{name}.pdf", content=content)


@pytest.fixture()
def env(db_session, monkeypatch):
    seed_policies(db_session)
    ran = []

    async def runner(job_id):
        ran.append(job_id)

    def override_db():
        yield db_session

    async def no_sleep(_):
        return None

    monkeypatch.setattr(eval_service, "asyncio", SimpleNamespace(sleep=no_sleep, to_thread=asyncio.to_thread))
    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_job_runner] = lambda: runner
    try:
        yield SimpleNamespace(client=TestClient(app), db=db_session, ran=ran)
    finally:
        app.dependency_overrides.clear()


def process(env, job_id, *, downloader=None, soap=None):
    asyncio.run(eval_service.process_job(
        job_id,
        session_factory=env.db.session_factory,
        soap_provider=lambda: soap or FakeSoap(),
        downloader=downloader or Downloader(),
    ))
    env.db.expire_all()


# ------------------------------------------------------------------ endpoint

def test_submission_is_accepted_and_queued_without_echoing_the_urls(env):
    response = env.client.post("/api/eval/claims", json=PAYLOAD)

    assert response.status_code == 202
    assert response.json() == {"claim_id": "EVAL-1", "status": "queued",
                               "status_url": "/api/eval/claims/EVAL-1"}
    assert "SECRET-TOKEN" not in response.text
    assert len(env.ran) == 1

    status = env.client.get("/api/eval/claims/EVAL-1")
    assert status.json() == {"claim_id": "EVAL-1", "status": "queued", "error": None}
    assert "SECRET-TOKEN" not in status.text


def test_the_request_releases_its_database_connection_before_the_job_starts(env):
    """A queued job must not pin the submitting request's connection.

    Under a burst of submissions the request sessions alone used the whole
    connection pool; the jobs then waited for a connection on the event loop
    and the server stopped answering.  The request has to be finished with
    the database by the time its background job begins.
    """
    state = {"closed": False, "closed_when_job_started": None}

    def tracked_db():
        session = env.db.session_factory()
        original_close = session.close

        def close():
            state["closed"] = True
            original_close()

        session.close = close
        yield session   # no ``finally: close()``: only the endpoint itself may release it

    async def runner(job_id):
        state["closed_when_job_started"] = state["closed"]

    app.dependency_overrides[get_db] = tracked_db
    app.dependency_overrides[get_job_runner] = lambda: runner

    response = env.client.post("/api/eval/claims", json=PAYLOAD)

    assert response.status_code == 202
    assert state["closed_when_job_started"] is True


def test_resubmitting_the_same_claim_does_not_start_a_second_job(env):
    env.client.post("/api/eval/claims", json=PAYLOAD)
    again = env.client.post("/api/eval/claims", json=PAYLOAD)

    assert again.status_code == 202
    assert len(env.ran) == 1
    assert len(env.db.scalars(select(ProcessingJob)).all()) == 1


def test_same_claim_id_with_another_policy_number_is_a_conflict(env):
    env.db.add(Claim(claim_number="EVAL-1", policy_number="STH9999999"))
    env.db.commit()
    assert env.client.post("/api/eval/claims", json=PAYLOAD).status_code == 409


@pytest.mark.parametrize("change", [
    {"claim_id": ""}, {"claim_id": "bad id/with slash"}, {"claim_id": "../x"},
    {"policy_number": ""}, {"file_urls": []}, {"file_urls": ["u"] * 21},
])
def test_invalid_submissions_are_rejected(env, change):
    assert env.client.post("/api/eval/claims", json={**PAYLOAD, **change}).status_code == 422
    assert env.ran == []


def test_file_urls_accepts_the_documented_aliases(env):
    body = {k: v for k, v in PAYLOAD.items() if k != "file_urls"}
    for index, alias in enumerate(("files", "documents", "urls")):
        response = env.client.post(
            "/api/eval/claims",
            json={**body, "claim_id": f"EVAL-A{index}", alias: PAYLOAD["file_urls"]})
        assert response.status_code == 202, alias


def test_status_of_an_unknown_claim_is_404(env):
    assert env.client.get("/api/eval/claims/NOPE").status_code == 404


# --------------------------------------------------------------- job processing

def submit_and_process(env, **kwargs):
    env.client.post("/api/eval/claims", json=PAYLOAD)
    job = env.db.scalars(select(ProcessingJob)).one()
    process(env, job.id, **kwargs)
    return job


def test_a_job_downloads_stores_adjudicates_and_reports(env):
    soap = FakeSoap()
    job = submit_and_process(env, soap=soap)

    assert job.status == "completed" and job.error is None and job.attempts == 1
    claim = env.db.scalars(select(Claim)).one()
    assert claim.network_declared is True and len(claim.documents) == 3
    assert claim.status == "adjudicated"

    body = env.client.get("/api/eval/claims/EVAL-1").json()
    assert body["status"] == "completed"
    assert body["decision"] == "approve"                    # lower-case, like the gold set
    assert body["payable_amount"] == 51300.0 and body["billed_amount"] == 51950.0
    assert body["currency"] == "INR" and body["indicative"] is False
    assert "5.1" in body["policy_clauses"] and "2.1" not in body["policy_clauses"]
    assert body["extracted_fields"]["patient_name"] == "Test Patient"
    assert body["extracted_field_sources"]["patient_name"]["filename"]
    assert body["extracted_fields"]["bill_reconciliation"] == "reconciled"
    assert body["soap_submitted"] is False
    assert body["network_declared"] is True
    assert "SECRET-TOKEN" not in env.client.get("/api/eval/claims/EVAL-1").text
    assert soap.submissions == []                           # evaluating never submits


def test_a_query_is_reported_as_indicative(env):
    from .scenario import not_found
    submit_and_process(env, soap=FakeSoap(lookup_error=not_found()))
    body = env.client.get("/api/eval/claims/EVAL-1").json()
    assert body["decision"] == "query" and body["indicative"] is True
    assert body["review_reasons"]


def test_one_unavailable_file_is_recorded_and_the_rest_are_still_processed(env):
    job = submit_and_process(env, downloader=Downloader(fail={"card"}))

    assert job.status == "completed"
    assert "file 3" in job.error and "SECRET-TOKEN" not in job.error
    assert len(env.db.scalars(select(Claim)).one().documents) == 2


def test_a_job_with_no_retrievable_document_fails_visibly(env):
    job = submit_and_process(env, downloader=Downloader(fail={"bill", "discharge", "card"}))

    assert job.status == "failed"
    body = env.client.get("/api/eval/claims/EVAL-1").json()
    assert body["status"] == "failed" and "No document could be retrieved" in body["error"]
    assert "SECRET-TOKEN" not in body["error"]


def test_content_that_is_not_a_document_is_refused_not_stored(env):
    payload = {**PAYLOAD, "file_urls": [SIGNED.format(name="bill"), SIGNED.format(name="junk")]}
    env.client.post("/api/eval/claims", json=payload)
    job = env.db.scalars(select(ProcessingJob)).one()
    process(env, job.id)

    assert len(env.db.scalars(select(Claim)).one().documents) == 1
    assert "file 2" in job.error


def test_a_core_system_outage_is_retried_then_the_job_fails_visibly(env):
    soap = FakeSoap(lookup_error=SOAPClientError("SOAP HTTP request failed: timeout"))
    job = submit_and_process(env, soap=soap)

    assert job.status == "failed" and job.attempts == eval_service.MAX_JOB_ATTEMPTS
    assert len(soap.lookups) == eval_service.MAX_JOB_ATTEMPTS

    # a failed job can be submitted again and then succeeds
    failed_id = job.id   # the endpoint closes the (here shared) session, detaching ``job``
    env.client.post("/api/eval/claims", json=PAYLOAD)
    retry = env.db.scalars(select(ProcessingJob).order_by(ProcessingJob.created_at.desc())).first()
    assert retry.id != failed_id and retry.status == "queued"
    process(env, retry.id)
    assert retry.status == "completed"


def test_reprocessing_does_not_duplicate_documents(env):
    job = submit_and_process(env)
    job.status = "queued"          # as if the process died after storing the files
    env.db.commit()
    process(env, job.id)

    assert len(env.db.scalars(select(Claim)).one().documents) == 3
    assert job.status == "completed"


def test_finished_jobs_are_not_run_again(env):
    job = submit_and_process(env)
    downloader = Downloader()
    process(env, job.id, downloader=downloader)
    assert downloader.requested == []


def test_interrupted_jobs_are_found_for_resumption(env):
    env.client.post("/api/eval/claims", json=PAYLOAD)
    env.client.post("/api/eval/claims", json={**PAYLOAD, "claim_id": "EVAL-2"})
    done = env.db.scalars(select(ProcessingJob).where(ProcessingJob.claim_number == "EVAL-2")).one()
    done.status = "completed"
    env.db.commit()

    pending = eval_service.incomplete_job_ids(env.db.session_factory)
    assert len(pending) == 1


def test_resubmitting_a_completed_claim_returns_the_existing_result(env):
    submit_and_process(env)
    response = env.client.post("/api/eval/claims", json=PAYLOAD)
    assert response.json()["status"] == "completed"
    assert len(env.ran) == 1


def test_deciding_clauses_leave_out_the_generic_ones():
    adjudication = SimpleNamespace(
        rules_applied=[
            {"clause": "2.1", "status": "applied"}, {"clause": "5.1", "status": "applied"},
            {"clause": "4.1", "status": "passed"}, {"clause": "3.2", "status": "failed"},
        ],
        review_reasons=[{"clause": "1.1"}, {"clause": None}],
    )
    assert eval_service.deciding_clauses(adjudication) == ["1.1", "3.2", "5.1"]


def test_concurrent_jobs_are_bounded_so_a_burst_cannot_exhaust_the_database_pool(monkeypatch):
    """A burst of submissions must queue, not run all at once (found when 20 claims
    submitted together stalled a server whose pool holds 15 connections)."""
    from app.core.config import settings

    monkeypatch.setattr(settings, "max_concurrent_jobs", 3)
    monkeypatch.setattr(eval_service, "_slots", None)
    running = {"now": 0, "max": 0, "done": 0}

    async def fake_attempt(job_id, *args):
        running["now"] += 1
        running["max"] = max(running["max"], running["now"])
        await asyncio.sleep(0.02)
        running["now"] -= 1
        running["done"] += 1
        return None

    monkeypatch.setattr(eval_service, "_run_once", fake_attempt)

    async def burst():
        await asyncio.gather(*(eval_service.process_job(i) for i in range(12)))

    asyncio.run(burst())
    assert running["done"] == 12 and running["max"] == 3


def test_a_retrying_job_waits_outside_its_slot(monkeypatch):
    """With one slot, a job backing off before a retry must not block the others."""
    from app.core.config import settings

    monkeypatch.setattr(settings, "max_concurrent_jobs", 1)
    monkeypatch.setattr(eval_service, "_slots", None)
    order = []
    attempts = {"a": 0}

    async def fake_attempt(job_id, *args):
        order.append(job_id)
        if job_id == "a":
            attempts["a"] += 1
            return 0.05 if attempts["a"] == 1 else None      # first try asks for a retry
        return None

    async def real_sleep(seconds):
        await asyncio.sleep(seconds)

    monkeypatch.setattr(eval_service, "_run_once", fake_attempt)
    monkeypatch.setattr(eval_service, "asyncio", SimpleNamespace(sleep=real_sleep, to_thread=asyncio.to_thread))

    async def both():
        await asyncio.gather(eval_service.process_job("a"), eval_service.process_job("b"))

    asyncio.run(both())
    assert order == ["a", "b", "a"]        # b ran while a was backing off
