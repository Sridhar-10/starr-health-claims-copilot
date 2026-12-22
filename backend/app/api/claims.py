
from uuid import UUID

from app.models.document import ClaimDocument
from app.schemas.document import ClaimDocumentResponse

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select, func
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.models.claim import Claim
from app.schemas.claim import (
    ClaimCreate,
    ClaimResponse,
    ClaimListResponse,
)

router = APIRouter(prefix="/claims", tags=["Claims"])


@router.post(
    "",
    response_model=ClaimResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_claim(
    payload: ClaimCreate,
    db: Session = Depends(get_db),
):
    if (
        payload.admission_date
        and payload.discharge_date
        and payload.discharge_date < payload.admission_date
    ):
        raise HTTPException(
            status_code=422,
            detail="Discharge date cannot be before admission date",
        )

    claim = Claim(**payload.model_dump())

    db.add(claim)

    try:
        db.commit()
        db.refresh(claim)
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=409,
            detail="Claim number already exists",
        )

    return claim


@router.get("", response_model=ClaimListResponse)
def list_claims(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=20, ge=1, le=100),
    db: Session = Depends(get_db),
):
    total = db.scalar(
        select(func.count()).select_from(Claim)
    )

    claims = db.scalars(
        select(Claim)
        .order_by(Claim.created_at.desc())
        .offset(skip)
        .limit(limit)
    ).all()

    return {
        "total": total or 0,
        "items": claims,
    }


@router.get("/{claim_id}", response_model=ClaimResponse)
def get_claim(
    claim_id: UUID,
    db: Session = Depends(get_db),
):
    claim = db.get(Claim, claim_id)

    if not claim:
        raise HTTPException(
            status_code=404,
            detail="Claim not found",
        )

    return claim


@router.get(
    "/{claim_id}/documents",
    response_model=list[ClaimDocumentResponse],
)
def list_claim_documents(
    claim_id: UUID,
    db: Session = Depends(get_db),
):
    claim = db.get(Claim, claim_id)

    if not claim:
        raise HTTPException(
            status_code=404,
            detail="Claim not found",
        )

    return db.scalars(
        select(ClaimDocument)
        .where(ClaimDocument.claim_id == claim_id)
        .order_by(ClaimDocument.created_at.desc())
    ).all()
