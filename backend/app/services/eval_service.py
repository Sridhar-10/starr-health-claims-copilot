"""Asynchronous processing behind the evaluation hook.

Each submission is a durable ``ProcessingJob`` row.  The job downloads the
files (SSRF-safe), stores and OCRs them, adjudicates the claim and records
the outcome.  Jobs that were queued/running when the process stopped are
resumed on start-up, so a restart cannot lose a submission.  Nothing here
submits to the core system: that stays an explicit, separate action.
"""

import asyncio
import hashlib
import logging
from asyncio import Semaphore, get_running_loop
from collections.abc import Callable
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.database import SessionLocal
from app.core.deps import get_soap_client
from app.models.claim import Claim
from app.models.job import ProcessingJob
from app.schemas.eval import EvalClaimRequest
from app.services import adjudication_service as svc
from app.services.claim_evidence_service import build_claim_evidence, document_views_from_claim
from app.services.document_storage import DocumentRejected, store_document
from app.services.download_service import DownloadError, download_file, redact_url

logger = logging.getLogger(__name__)

MAX_JOB_ATTEMPTS = 3

QUEUED, RUNNING, COMPLETED, FAILED = "queued", "running", "completed", "failed"

# Clauses that explain a payable amount or a rejection (not the generic 2.1).
DECIDING_STATUSES = {"applied", "failed"}
NON_DECIDING_CLAUSES = {"2.1", "1.2", "7.1"}


class ClaimConflict(Exception):
    """An existing claim with this id has a different policy number."""


def enqueue(db: Session, request: EvalClaimRequest) -> tuple[ProcessingJob, bool]:
    """Create (or reuse) the job for ``request``.  Returns ``(job, is_new)``."""
    existing_claim = db.scalars(
        select(Claim).where(Claim.claim_number == request.claim_id)
    ).first()

    if existing_claim and existing_claim.policy_number != request.policy_number:
        raise ClaimConflict(
            f"Claim {request.claim_id} already exists with a different policy number."
        )

    job = db.scalars(
        select(ProcessingJob)
        .where(ProcessingJob.claim_number == request.claim_id)
        .order_by(ProcessingJob.created_at.desc())
    ).first()

    if job and job.status in (QUEUED, RUNNING, COMPLETED):
        return job, False

    job = ProcessingJob(
        claim_number=request.claim_id,
        claim_id=existing_claim.id if existing_claim else None,
        status=QUEUED,
        payload={
            "policy_number": request.policy_number,
            "file_urls": request.file_urls,   # may carry signed tokens: never echoed
            "network": request.network,
        },
    )
    db.add(job)
    db.commit()
    db.refresh(job)
    return job, True


def _set_job(db: Session, job: ProcessingJob, **fields) -> None:
    for key, value in fields.items():
        setattr(job, key, value)
    db.commit()


_slots: tuple | None = None


def _job_slots() -> Semaphore:
    """Bound how many jobs run at once.

    Every running job holds a database connection and does OCR.  An unbounded
    burst of submissions exhausts the connection pool, and because the waiting
    happens on the event loop the whole server then stalls.  Jobs beyond the
    limit simply stay ``queued`` until a slot frees up.
    """
    global _slots
    loop = get_running_loop()
    if _slots is None or _slots[0] is not loop:
        _slots = (loop, Semaphore(max(1, settings.max_concurrent_jobs)))
    return _slots[1]


async def process_job(
    job_id,
    session_factory: Callable[[], Session] = SessionLocal,
    soap_provider: Callable[[], Any] = get_soap_client,
    downloader=download_file,
) -> None:
    """Run a job, retrying transient failures.  The retry back-off happens
    *outside* the concurrency slot so a waiting job never blocks others."""
    while True:
        async with _job_slots():
            delay = await _run_once(job_id, session_factory, soap_provider, downloader)
        if delay is None:
            return
        await asyncio.sleep(delay)


async def _run_once(job_id, session_factory, soap_provider, downloader) -> float | None:
    """One attempt.  Returns ``None`` when finished, or seconds to wait before retrying."""
    db = session_factory()

    try:
        job = db.get(ProcessingJob, job_id)
        if job is None or job.status in (COMPLETED, FAILED):
            return None

        _set_job(db, job, status=RUNNING, attempts=job.attempts + 1, error=None)
        payload = job.payload

        claim = db.scalars(
            select(Claim).where(Claim.claim_number == job.claim_number)
        ).first()
        if claim is None:
            claim = Claim(
                claim_number=job.claim_number,
                policy_number=payload["policy_number"],
                network_declared=payload.get("network"),
            )
            db.add(claim)
            db.commit()
            db.refresh(claim)
        _set_job(db, job, claim_id=claim.id)

        known_hashes = {d.sha256 for d in claim.documents}
        errors: list[str] = []

        for index, url in enumerate(payload["file_urls"], start=1):
            try:
                downloaded = await downloader(url, index=index)
                digest = hashlib.sha256(downloaded.content).hexdigest()
                if digest in known_hashes:
                    continue  # resumed job: this file is already stored
                store_document(db, claim, downloaded.filename, downloaded.content)
                known_hashes.add(digest)
            except (DownloadError, DocumentRejected) as exc:
                detail = getattr(exc, "detail", None) or str(exc)
                errors.append(f"file {index} ({redact_url(url)}): {detail}")

        db.refresh(claim)

        if errors and not claim.documents:
            raise RuntimeError("No document could be retrieved: " + "; ".join(errors))

        await asyncio.to_thread(svc.ensure_extractions, db, claim)
        await svc.run_adjudication(db, claim, soap_provider(), actor="eval-hook")

        _set_job(db, job, status=COMPLETED,
                 error="; ".join(errors) if errors else None)
        return None

    except Exception as exc:  # noqa: BLE001 - recorded on the job
        logger.exception("Evaluation job %s failed", job_id)
        db.rollback()
        job = db.get(ProcessingJob, job_id)
        if job is not None:
            retry = job.attempts < MAX_JOB_ATTEMPTS and isinstance(exc, svc.ProcessingError)
            _set_job(db, job, status=QUEUED if retry else FAILED,
                     error=f"{type(exc).__name__}: {str(exc)[:500]}")
            if retry:
                return float(min(2 ** job.attempts, 10))
        return None
    finally:
        db.close()


def incomplete_job_ids(session_factory: Callable[[], Session] = SessionLocal) -> list:
    """Jobs interrupted by a restart (queued or running)."""
    db = session_factory()
    try:
        return list(db.scalars(
            select(ProcessingJob.id).where(ProcessingJob.status.in_((QUEUED, RUNNING)))
        ).all())
    finally:
        db.close()


# ---------------------------------------------------------------------------
# status payload
# ---------------------------------------------------------------------------

def deciding_clauses(adjudication) -> list[str]:
    clauses = {
        r["clause"] for r in (adjudication.rules_applied or [])
        if r.get("status") in DECIDING_STATUSES and r["clause"] not in NON_DECIDING_CLAUSES
    }
    clauses |= {
        r["clause"] for r in (adjudication.review_reasons or []) if r.get("clause")
    }
    return sorted(clauses)


def extracted_fields(claim: Claim) -> tuple[dict, dict]:
    """Flat extracted values plus where each came from."""
    evidence = build_claim_evidence(document_views_from_claim(claim), claim.policy_number)

    values: dict[str, Any] = {}
    sources: dict[str, Any] = {}

    for name in ("patient_name", "policy_number", "admission_date", "discharge_date",
                 "diagnosis", "procedure", "hospital_name", "age", "plan", "sum_insured",
                 "date_of_birth"):
        obs = next((o for o in evidence["fields"].get(name, []) if o["valid"]), None)
        if obs:
            values[name] = obs["value"]
            sources[name] = {"document_id": obs["document_id"], "filename": obs["filename"],
                             "snippet": obs["snippet"]}

    bill = evidence["bill"]
    if bill:
        parsed = bill["parsed"]
        values["total_billed"] = str(parsed["subtotal"])
        values["printed_bill_total"] = str(parsed["total"]) if parsed["total"] is not None else None
        values["bill_line_items"] = {k: str(v) for k, v in parsed["items"].items()}
        values["bill_reconciliation"] = parsed["reconciliation_status"]
        sources["total_billed"] = {"document_id": bill["document_id"], "filename": bill["filename"],
                                   "snippet": parsed["total_evidence"]}

    return values, sources


def status_payload(db: Session, claim_number: str) -> dict | None:
    job = db.scalars(
        select(ProcessingJob)
        .where(ProcessingJob.claim_number == claim_number)
        .order_by(ProcessingJob.created_at.desc())
    ).first()

    if job is None:
        return None

    payload: dict[str, Any] = {
        "claim_id": claim_number,
        "status": {QUEUED: "queued", RUNNING: "processing",
                   COMPLETED: "completed", FAILED: "failed"}[job.status],
        "error": job.error if job.status == FAILED else None,
    }

    if job.status != COMPLETED:
        return payload

    claim = db.scalars(select(Claim).where(Claim.claim_number == claim_number)).first()
    adjudication = svc.latest_adjudication(db, claim.id) if claim else None
    if not claim or not adjudication:
        return payload

    values, sources = extracted_fields(claim)

    payload.update({
        # lower-case to match the format of the supplied gold set
        "decision": adjudication.decision.lower(),
        "payable_amount": float(adjudication.payable_amount),
        "billed_amount": float(adjudication.billed_amount),
        "currency": "INR",
        "indicative": adjudication.decision == "QUERY",
        "reason": adjudication.explanation,
        "policy_clauses": deciding_clauses(adjudication),
        "review_reasons": adjudication.review_reasons or [],
        "assumptions": adjudication.assumptions or [],
        "extracted_fields": values,
        "extracted_field_sources": sources,
        "fraud_flags": [
            {"type": f.flag_type, "severity": f.severity, "description": f.description}
            for f in claim.fraud_flags
        ],
        "network_declared": claim.network_declared,
        "claim_status": claim.status,
        "soap_submitted": bool(adjudication.soap_status),
    })
    return payload
