"""Evaluation hook: submit a claim by file URLs, poll for the result."""

from collections.abc import Callable

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.schemas.eval import EvalClaimAccepted, EvalClaimRequest
from app.services import eval_service

router = APIRouter(prefix="/api/eval", tags=["Evaluation"])


def get_job_runner() -> Callable:
    """The coroutine function that processes a job (overridable in tests)."""
    return eval_service.process_job


@router.post("/claims", response_model=EvalClaimAccepted, status_code=202)
async def submit_claim(
    request: EvalClaimRequest,
    background: BackgroundTasks,
    db: Session = Depends(get_db),
    runner: Callable = Depends(get_job_runner),
):
    try:
        job, is_new = eval_service.enqueue(db, request)
    except eval_service.ClaimConflict as exc:
        raise HTTPException(status_code=409, detail=str(exc))

    job_id, job_status = job.id, job.status

    # Give the connection back now.  The dependency would otherwise keep this
    # session checked out until the background job ends, so a burst of
    # submissions could pin the whole pool and stall the server.
    db.close()

    if is_new:
        background.add_task(runner, job_id)

    return EvalClaimAccepted(
        claim_id=request.claim_id,
        status={"queued": "queued", "running": "processing",
                "completed": "completed", "failed": "failed"}[job_status],
        status_url=f"/api/eval/claims/{request.claim_id}",
    )


@router.get("/claims/{claim_id}")
def claim_status(claim_id: str, db: Session = Depends(get_db)):
    payload = eval_service.status_payload(db, claim_id)
    if payload is None:
        raise HTTPException(status_code=404, detail="No submission found for this claim")
    return payload
