
from datetime import date
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field


class ExtractedField(BaseModel):
    value: str | date | Decimal | None = None
    evidence: str | None = None
    confidence: float | None = Field(default=None, ge=0, le=1)


class StructuredClaimExtraction(BaseModel):
    patient_name: ExtractedField = Field(default_factory=ExtractedField)
    policy_number: ExtractedField = Field(default_factory=ExtractedField)
    diagnosis: ExtractedField = Field(default_factory=ExtractedField)
    admission_date: ExtractedField = Field(default_factory=ExtractedField)
    discharge_date: ExtractedField = Field(default_factory=ExtractedField)
    billed_amount: ExtractedField = Field(default_factory=ExtractedField)
    hospital_name: ExtractedField = Field(default_factory=ExtractedField)

    model_config = ConfigDict(extra="forbid")
