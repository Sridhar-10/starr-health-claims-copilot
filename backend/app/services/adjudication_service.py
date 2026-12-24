"""DB-backed adjudication workflow.

Orchestrates: extraction -> SOAP member lookup -> pure pipeline -> persistence
-> (separately, explicitly authorised) idempotent SOAP submission, plus
officer review with an audit trail.
"""

import logging
from datetime import date, datetime, timezone
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.adjudication import Adjudication, FraudFlag
from app.models.audit import AuditLog
from app.models.claim import Claim
from app.models.policy import Policy
from app.schemas.adjudication import Decision
from app.services import claim_workflow as wf
from app.services.adjudication_engine import EngineConfig, add_months
from app.services.adjudication_pipeline import (
    PolicyContext,
    assess_claim,
    first_observation,
)
from app.services.claim_evidence_service import (
    build_claim_evidence,
    document_views_from_claim,
    jsonable,
)
from app.services.extraction_service import process_document_extraction
from app.services.fraud_service import (
    bill_fingerprint,
    duplicate_submission_flags,
    issues_from_flags,
)
from app.services.soap_client import SOAPClientError, SOAPFaultError, StarrSOAPClient

logger = logging.getLogger(__name__)

# SOAP faults that mean "this member/request is not usable" (no retry).
SOAP_TERMINAL_FAULTS = {"POLICY_NOT_FOUND", "INVALID_REQUEST"}


class ProcessingError(Exception):
    """A transient failure (SOAP/network); the claim can be re-processed."""


class SubmissionError(Exception):
    """A decision cannot be submitted in the claim's current state."""


# ---------------------------------------------------------------------------
# context loading
# ---------------------------------------------------------------------------

def load_policy_contexts(db: Session) -> dict[str, PolicyContext]:
    """Latest ingested version of each product with structured rules."""
    contexts: dict[str, PolicyContext] = {}

    for policy in db.scalars(select(Policy).order_by(Policy.version)).all():
        rules = (policy.rules or {}).get("structured_rules")
        wording = (policy.rules or {}).get("full_text")
        if not rules or not wording:
            continue
        contexts[policy.policy_number] = PolicyContext(
            product_code=policy.policy_number,
            rules=rules,
            wording=wording,
            policy_id=str(policy.id),
        )

    return contexts


def latest_adjudication(db: Session, claim_id) -> Adjudication | None:
    return db.scalars(
        select(Adjudication)
        .where(Adjudication.claim_id == claim_id)
        .order_by(Adjudication.created_at.desc())
    ).first()


def _policy_year_window(first_start: date, on: date) -> tuple[date, date]:
    """The policy year (anniversary to anniversary) containing ``on``."""
    years = max(
        on.year - first_start.year
        - ((on.month, on.day) < (first_start.month, first_start.day)),
        0,
    )
    return add_months(first_start, 12 * years), add_months(first_start, 12 * (years + 1))


def prior_utilisation(
    db: Session,
    claim: Claim,
    first_start: date | None,
    admission: date | None,
) -> Decimal:
    """Payable already decided in this system for the same policy year.

    Only claims known to this system are visible; SOAP does not expose prior
    utilisation (the engine records that as an assumption).
    """
    if not first_start or not admission:
        return Decimal("0")

    window_start, window_end = _policy_year_window(first_start, admission)
    total = Decimal("0")

    others = db.scalars(
        select(Claim).where(
            Claim.policy_number == claim.policy_number,
            Claim.id != claim.id,
        )
    ).all()

    for other in others:
        if not other.admission_date:
            continue
        if not (window_start <= other.admission_date.date() < window_end):
            continue
        adjudication = latest_adjudication(db, other.id)
        if adjudication and adjudication.decision in (
            Decision.APPROVE.value, Decision.PARTIAL.value
        ):
            total += Decimal(str(adjudication.payable_amount))

    return total


def _duplicate_lookup(db: Session, claim: Claim):
    def lookup(fingerprint: str, bill: dict) -> list[dict]:
        rows = db.execute(
            select(Claim.claim_number, Claim.created_at)
            .join(Adjudication, Adjudication.claim_id == Claim.id)
            .where(
                Adjudication.bill_fingerprint == fingerprint,
                Claim.id != claim.id,
            )
        ).all()

        mine = (claim.created_at, claim.claim_number)
        earlier, later = set(), set()
        for number, created in rows:
            (earlier if (created, number) < mine else later).add(number)

        return duplicate_submission_flags(
            fingerprint, sorted(earlier), sorted(later), bill
        )

    return lookup


# ---------------------------------------------------------------------------
# adjudication
# ---------------------------------------------------------------------------

def ensure_extractions(db: Session, claim: Claim) -> int:
    """Run OCR/extraction for documents that have none yet."""
    processed = 0
    for document in claim.documents:
        if document.extraction is None or document.processing_status != "completed":
            process_document_extraction(document, db)
            processed += 1
    if processed:
        db.refresh(claim)
    return processed


async def fetch_member(soap: StarrSOAPClient, policy_number: str) -> dict | None:
    """SOAP GetPolicy; ``None`` for a policy the core system does not know."""
    try:
        return await soap.get_policy(policy_number)
    except SOAPFaultError as exc:
        if exc.fault_code in SOAP_TERMINAL_FAULTS:
            logger.info("SOAP: policy lookup refused (%s)", exc.fault_code)
            return None
        raise ProcessingError(f"SOAP lookup failed: {exc.fault_code}") from exc
    except SOAPClientError as exc:
        raise ProcessingError(f"SOAP lookup failed: {exc}") from exc


def _audit(db, claim, actor, action, previous=None, new=None, reason=None):
    db.add(AuditLog(
        claim_id=claim.id, actor=actor, action=action,
        previous_value=previous, new_value=new, reason=reason,
    ))


def _fill_claim_record(claim: Claim, outcome: dict, member: dict | None) -> None:
    """Populate blank Claim columns from document consensus (never overwrite)."""
    facts, result, evidence = outcome["facts"], outcome["result"], outcome["evidence"]

    def as_dt(value):
        return datetime.combine(date.fromisoformat(value), datetime.min.time()) if value else None

    if claim.patient_name is None and facts["patient_name"]:
        claim.patient_name = facts["patient_name"]
    if claim.diagnosis is None and facts["diagnosis"]:
        claim.diagnosis = facts["diagnosis"]
    if claim.admission_date is None:
        claim.admission_date = as_dt(facts["admission_date"])
    if claim.discharge_date is None:
        claim.discharge_date = as_dt(facts["discharge_date"])
    if claim.billed_amount is None and result.billed_amount:
        claim.billed_amount = result.billed_amount
    if claim.hospital_name is None:
        hospital = first_observation(evidence, "hospital_name")
        if hospital:
            claim.hospital_name = str(hospital["value"])[:255]
    if claim.patient_age is None and member and member.get("DateOfBirth") and facts["admission_date"]:
        dob = date.fromisoformat(member["DateOfBirth"][:10])
        adm = date.fromisoformat(facts["admission_date"])
        claim.patient_age = adm.year - dob.year - ((adm.month, adm.day) < (dob.month, dob.day))


async def run_adjudication(
    db: Session,
    claim: Claim,
    soap: StarrSOAPClient,
    *,
    actor: str = "system",
    config: EngineConfig | None = None,
) -> dict:
    """Adjudicate ``claim`` and persist the result.  Returns the pipeline outcome
    plus the stored ``adjudication`` row."""
    previous_status = wf.transition(claim, wf.PROCESSING)
    db.commit()

    try:
        ensure_extractions(db, claim)
        member = await fetch_member(soap, claim.policy_number)

        contexts = load_policy_contexts(db)

        first_start = None
        if member and member.get("FirstPolicyStartDate"):
            try:
                first_start = date.fromisoformat(member["FirstPolicyStartDate"][:10])
            except ValueError:
                pass

        # Admission date is needed for the policy-year window; take it from a
        # preliminary evidence pass (pure and cheap).
        preliminary = build_claim_evidence(document_views_from_claim(claim), claim.policy_number)
        admission_values = {o["value"] for o in preliminary["fields"].get("admission_date", []) if o["valid"]}
        admission = date.fromisoformat(next(iter(admission_values))) if len(admission_values) == 1 else None

        bill_for_fingerprint = preliminary["bill"]
        fingerprint = bill_fingerprint(bill_for_fingerprint)
        duplicate_flags = (
            _duplicate_lookup(db, claim)(fingerprint, bill_for_fingerprint)
            if fingerprint else []
        )

        outcome = assess_claim(
            claim_number=claim.claim_number,
            claim_policy_number=claim.policy_number,
            documents=document_views_from_claim(claim),
            soap_policy=member,
            policies=contexts,
            prior_utilisation=prior_utilisation(db, claim, first_start, admission),
            network_declared=claim.network_declared,
            extra_issues=issues_from_flags(duplicate_flags),
            extra_flags=duplicate_flags,
            config=config,
        )
    except Exception:
        db.rollback()
        claim = db.get(Claim, claim.id)
        wf.transition(claim, wf.FAILED)
        _audit(db, claim, actor, "adjudication.failed", {"status": previous_status}, {"status": wf.FAILED})
        db.commit()
        raise

    result = outcome["result"]
    payload = result.model_dump(mode="json")
    previous = latest_adjudication(db, claim.id)

    adjudication = Adjudication(
        claim_id=claim.id,
        decision=result.decision.value,
        status=result.status,
        source="engine",
        billed_amount=result.billed_amount,
        payable_amount=result.payable_amount,
        explanation=result.explanation,
        evidence=payload["evidence"],
        rules_applied=payload["rules_applied"],
        calculation=payload["calculation"],
        review_reasons=payload["review_reasons"],
        assumptions=payload["assumptions"],
        engine_version=result.engine_version,
        bill_fingerprint=fingerprint,
        supersedes_id=previous.id if previous else None,
    )
    db.add(adjudication)

    # Flags are derived data: replace the previous engine-generated set.
    for old in list(claim.fraud_flags):
        db.delete(old)
    db.flush()
    for flag in outcome["flags"]:
        db.add(FraudFlag(
            claim_id=claim.id,
            flag_type=flag["flag_type"],
            severity=flag["severity"],
            description=flag["description"],
            evidence=jsonable(flag["evidence"]),
        ))

    _fill_claim_record(claim, outcome, member)
    wf.transition(
        claim,
        wf.REVIEW_REQUIRED if result.decision == Decision.QUERY else wf.ADJUDICATED,
    )
    _audit(
        db, claim, actor, "adjudication.run",
        {"status": previous_status,
         "decision": previous.decision if previous else None},
        {"status": claim.status, "decision": result.decision.value,
         "payable_amount": str(result.payable_amount),
         "engine_version": result.engine_version},
    )
    db.commit()
    db.refresh(adjudication)

    return {**outcome, "adjudication": adjudication}


# ---------------------------------------------------------------------------
# SOAP submission (idempotent)
# ---------------------------------------------------------------------------

def build_remarks(adjudication: Adjudication) -> str:
    """Short, PII-free remarks for the core system."""
    text = adjudication.explanation or adjudication.decision
    return text[:480]


async def submit_to_soap(
    db: Session,
    claim: Claim,
    soap: StarrSOAPClient,
    *,
    submitted_by: str,
) -> Adjudication:
    """Send the latest decision to the core system exactly once.

    The RequestId is stored on the adjudication *before* the call.  If the
    call times out or the process dies, calling this again re-sends the same
    RequestId, which the core system answers with the original result, so no
    duplicate submission can result.  A submission that already succeeded is
    returned without calling SOAP again.
    """
    adjudication = latest_adjudication(db, claim.id)

    if adjudication is None:
        raise SubmissionError("The claim has not been adjudicated yet.")

    if adjudication.soap_status:  # already submitted: idempotent no-op
        return adjudication

    if claim.status not in (wf.ADJUDICATED, wf.REVIEW_REQUIRED):
        raise SubmissionError(
            f"A claim in status '{claim.status}' cannot be submitted."
        )

    if adjudication.soap_request_id is None:
        adjudication.soap_request_id = f"{claim.claim_number}-{adjudication.id}"
        db.commit()

    try:
        response = await soap.submit_claim_decision(
            claim_id=claim.claim_number,
            decision=adjudication.decision,
            payable_amount=Decimal(str(adjudication.payable_amount)),
            remarks=build_remarks(adjudication),
            request_id=adjudication.soap_request_id,
        )
    except (SOAPClientError, SOAPFaultError) as exc:
        _audit(db, claim, submitted_by, "soap.submit_failed",
               None, {"request_id": adjudication.soap_request_id}, str(exc)[:500])
        db.commit()
        raise ProcessingError(f"SOAP submission failed: {exc}") from exc

    previous_status = wf.transition(claim, wf.SUBMITTED)
    adjudication.soap_reference_number = response.get("reference_number")
    adjudication.soap_status = response.get("status") or "SUBMITTED"
    adjudication.soap_response = response
    adjudication.soap_submitted_at = datetime.now(timezone.utc)
    _audit(
        db, claim, submitted_by, "soap.submit",
        {"status": previous_status},
        {"status": claim.status, "request_id": adjudication.soap_request_id,
         "reference_number": adjudication.soap_reference_number,
         "decision": adjudication.decision,
         "payable_amount": str(adjudication.payable_amount)},
    )
    db.commit()
    db.refresh(adjudication)
    return adjudication


# ---------------------------------------------------------------------------
# officer review
# ---------------------------------------------------------------------------

class ReviewError(Exception):
    pass


def officer_review(
    db: Session,
    claim: Claim,
    *,
    officer: str,
    decision: Decision,
    payable_amount: Decimal,
    reason: str,
) -> Adjudication:
    """Record an officer's resolution of a QUERY or override of the engine.

    Creates a new adjudication that supersedes the current one; nothing is
    overwritten and the change is written to the audit log.
    """
    current = latest_adjudication(db, claim.id)

    if current is None:
        raise ReviewError("The claim has not been adjudicated yet.")
    if claim.status == wf.SUBMITTED or current.soap_status:
        raise ReviewError("The decision was already submitted to the core system.")

    billed = Decimal(str(current.billed_amount))

    if payable_amount > billed:
        raise ReviewError("Payable amount cannot exceed the billed amount.")
    if decision == Decision.REJECT and payable_amount != 0:
        raise ReviewError("A rejection must have a payable amount of 0.")
    if decision in (Decision.APPROVE, Decision.PARTIAL) and payable_amount <= 0:
        raise ReviewError("An approval needs a payable amount above 0.")
    if decision == Decision.APPROVE and payable_amount != billed:
        # Mirrors the SOAP brief: approve = pay in full.
        raise ReviewError("APPROVE pays the billed amount in full; use PARTIAL otherwise.")
    if decision == Decision.PARTIAL and payable_amount >= billed:
        raise ReviewError("PARTIAL pays less than billed.")

    previous_status = claim.status
    target = wf.REVIEW_REQUIRED if decision == Decision.QUERY else wf.ADJUDICATED
    if claim.status != target and not wf.can_transition(claim.status, target):
        # Checked before anything is added to the session: a refused review
        # must leave no pending row behind.
        raise ReviewError(f"Claim in status '{claim.status}' cannot be reviewed.")

    record = Adjudication(
        claim_id=claim.id,
        decision=decision.value,
        status="review_required" if decision == Decision.QUERY else "ready",
        source="officer",
        billed_amount=current.billed_amount,
        payable_amount=payable_amount,
        explanation=f"Officer {officer}: {reason}",
        evidence=current.evidence,
        rules_applied=current.rules_applied,
        calculation=current.calculation,
        review_reasons=current.review_reasons,
        assumptions=current.assumptions,
        engine_version=current.engine_version,
        bill_fingerprint=current.bill_fingerprint,
        supersedes_id=current.id,
    )
    db.add(record)
    claim.status = target

    _audit(
        db, claim, officer, "officer.review",
        {"decision": current.decision, "payable_amount": str(current.payable_amount),
         "status": previous_status},
        {"decision": decision.value, "payable_amount": str(payable_amount),
         "status": claim.status},
        reason,
    )
    db.commit()
    db.refresh(record)
    return record
