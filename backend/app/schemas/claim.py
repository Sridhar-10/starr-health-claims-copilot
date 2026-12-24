
from datetime import datetime
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class ClaimCreate(BaseModel):
    claim_number: str = Field(min_length=1, max_length=100)
    policy_number: str = Field(min_length=1, max_length=100)

    patient_name: str | None = None
    patient_age: int | None = Field(default=None, ge=0, le=120)
    diagnosis: str | None = None

    admission_date: datetime | None = None
    discharge_date: datetime | None = None

    billed_amount: Decimal | None = Field(default=None, ge=0)


class ClaimResponse(BaseModel):
    id: UUID
    claim_number: str
    policy_number: str

    patient_name: str | None
    patient_age: int | None
    diagnosis: str | None

    admission_date: datetime | None
    discharge_date: datetime | None
    billed_amount: Decimal | None

    hospital_name: str | None = None
    network_declared: bool | None = None

    status: str
    created_at: datetime
    updated_at: datetime

    model_config = ConfigDict(from_attributes=True)


class ClaimListResponse(BaseModel):
    total: int
    items: list[ClaimResponse]
