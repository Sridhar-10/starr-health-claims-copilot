"""Adjudication, evidence, flags, officer review and core-system submission."""

import asyncio
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.deps import get_soap_client
from app.models.adjudication import Adjudication
from app.models.audit import AuditLog
from app.models.claim import Claim
from app.schemas.adjudication import (
    AdjudicationRecord,
    OfficerReviewRequest,
    SubmitRequest,
)
from app.services import adjudication_service as svc
from app.services.claim_evidence_service import (
    build_claim_evidence,
    document_views_from_claim,
    jsonable,
)
from app.services.claim_workflow import InvalidTransition
from app.services.soap_client import StarrSOAPClient

router = APIRouter(prefix="/claims/{claim_id}", tags=["Adjudication"])


def _claim_or_404(db: Session, claim_id: UUID) -> Claim:
    claim = db.get(Claim, claim_id)
    if not claim:
        raise HTTPException(status_code=404, detail="Claim not found")
    return claim


def _flag_dict(flag) -> dict:
    return {
        "id": str(flag.id),
        "flag_type": flag.flag_type,
        "severity": flag.severity,
        "description": flag.description,
        "evidence": flag.evidence,
        "created_at": flag.created_at.isoformat(),
    }


@router.post("/adjudicate")
async def adjudicate_claim(
    claim_id: UUID,
    db: Session = Depends(get_db),
    soap: StarrSOAPClient = Depends(get_soap_client),
):
    """Run (or re-run) the deterministic adjudication.  Does not contact the
    core system's decision endpoint: submission is a separate, explicit step."""
    claim = _claim_or_404(db, claim_id)

    try:
        await asyncio.to_thread(svc.ensure_extractions, db, claim)
        outcome = await svc.run_adjudication(db, claim, soap, actor="api")
    except InvalidTransition as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except svc.ProcessingError as exc:
        raise HTTPException(status_code=502, detail=str(exc))

    return {
        "adjudication": AdjudicationRecord.model_validate(outcome["adjudication"]),
        "fraud_flags": [_flag_dict(f) for f in claim.fraud_flags],
    }


@router.get("/adjudication", response_model=AdjudicationRecord)
def get_latest_adjudication(claim_id: UUID, db: Session = Depends(get_db)):
    _claim_or_404(db, claim_id)
    record = svc.latest_adjudication(db, claim_id)
    if not record:
        raise HTTPException(status_code=404, detail="Claim has not been adjudicated")
    return record


@router.get("/adjudications", response_model=list[AdjudicationRecord])
def list_adjudications(claim_id: UUID, db: Session = Depends(get_db)):
    _claim_or_404(db, claim_id)
    return db.scalars(
        select(Adjudication)
        .where(Adjudication.claim_id == claim_id)
        .order_by(Adjudication.created_at.desc())
    ).all()


@router.get("/evidence")
def get_evidence(claim_id: UUID, db: Session = Depends(get_db)):
    """Documents, extracted fields (with sources), bill reconciliation, issues."""
    claim = _claim_or_404(db, claim_id)
    evidence = build_claim_evidence(document_views_from_claim(claim), claim.policy_number)
    return jsonable(evidence)


@router.get("/fraud-flags")
def get_fraud_flags(claim_id: UUID, db: Session = Depends(get_db)):
    claim = _claim_or_404(db, claim_id)
    return [_flag_dict(f) for f in claim.fraud_flags]


@router.get("/audit-log")
def get_audit_log(claim_id: UUID, db: Session = Depends(get_db)):
    _claim_or_404(db, claim_id)
    rows = db.scalars(
        select(AuditLog)
        .where(AuditLog.claim_id == claim_id)
        .order_by(AuditLog.created_at.desc())
    ).all()
    return [
        {
            "id": str(r.id), "actor": r.actor, "action": r.action,
            "previous_value": r.previous_value, "new_value": r.new_value,
            "reason": r.reason, "created_at": r.created_at.isoformat(),
        }
        for r in rows
    ]


@router.post("/review", response_model=AdjudicationRecord)
def review_claim(
    claim_id: UUID,
    request: OfficerReviewRequest,
    db: Session = Depends(get_db),
):
    claim = _claim_or_404(db, claim_id)
    try:
        return svc.officer_review(
            db, claim,
            officer=request.officer,
            decision=request.decision,
            payable_amount=request.payable_amount,
            reason=request.reason,
        )
    except svc.ReviewError as exc:
        raise HTTPException(status_code=409, detail=str(exc))


@router.post("/submit", response_model=AdjudicationRecord)
async def submit_decision(
    claim_id: UUID,
    request: SubmitRequest,
    db: Session = Depends(get_db),
    soap: StarrSOAPClient = Depends(get_soap_client),
):
    """Send the current decision to the core system (idempotent)."""
    claim = _claim_or_404(db, claim_id)
    try:
        return await svc.submit_to_soap(db, claim, soap, submitted_by=request.submitted_by)
    except svc.SubmissionError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except InvalidTransition as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except svc.ProcessingError as exc:
        raise HTTPException(status_code=502, detail=str(exc))
