from datetime import datetime
from decimal import Decimal
from enum import Enum
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class Decision(str, Enum):
    APPROVE = "APPROVE"
    PARTIAL = "PARTIAL"
    REJECT = "REJECT"
    QUERY = "QUERY"


class EvidenceRef(BaseModel):
    """Where a fact came from: document, extracted field and source snippet."""

    document_id: str | None = None
    filename: str | None = None
    document_type: str | None = None
    field: str | None = None
    value: str | None = None
    snippet: str | None = None
    clause: str | None = None


class ReviewReason(BaseModel):
    code: str
    message: str
    severity: Literal["high", "medium", "low"] = "high"
    clause: str | None = None
    evidence: list[EvidenceRef] = Field(default_factory=list)


class RuleApplied(BaseModel):
    clause: str
    title: str
    status: Literal[
        "applied",
        "passed",
        "not_applicable",
        "failed",
        "needs_review",
        "not_evaluated",
        "informational",
    ]
    detail: str
    clause_text: str | None = None


class AdjudicationResult(BaseModel):
    model_config = ConfigDict(use_enum_values=False)

    claim_number: str | None = None
    status: Literal["ready", "review_required"]
    decision: Decision
    currency: str = "INR"

    billed_amount: Decimal
    payable_amount: Decimal
    # False when a figure could not be computed at all (payable_amount is 0).
    payable_computable: bool
    # True when the amount is what *would* be paid if the review reasons were
    # cleared (QUERY decisions); it is not an authorisation to pay.
    indicative: bool = False

    calculation: dict[str, Any] = Field(default_factory=dict)
    rules_applied: list[RuleApplied] = Field(default_factory=list)
    review_reasons: list[ReviewReason] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    evidence: list[EvidenceRef] = Field(default_factory=list)
    explanation: str = ""
    engine_version: str = ""


class AdjudicationRecord(BaseModel):
    """Stored adjudication as returned by the API."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    claim_id: UUID
    decision: str
    status: str | None = None
    source: str | None = None
    billed_amount: Decimal
    payable_amount: Decimal
    explanation: str
    evidence: list[Any]
    rules_applied: list[Any]
    calculation: dict[str, Any] | None = None
    review_reasons: list[Any] | None = None
    assumptions: list[str] | None = None
    engine_version: str | None = None
    soap_request_id: str | None = None
    soap_reference_number: str | None = None
    soap_status: str | None = None
    soap_submitted_at: datetime | None = None
    created_at: datetime


class OfficerReviewRequest(BaseModel):
    """Officer resolution of a QUERY / override of an engine decision."""

    officer: str = Field(min_length=1, max_length=255)
    decision: Decision
    payable_amount: Decimal = Field(ge=0)
    reason: str = Field(min_length=3)


class SubmitRequest(BaseModel):
    submitted_by: str = Field(min_length=1, max_length=255)
