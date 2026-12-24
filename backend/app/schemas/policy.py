from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class PolicyCreate(BaseModel):
    policy_number: str = Field(min_length=1, max_length=100)
    uin: str = Field(min_length=1, max_length=100)
    version: int = Field(default=1, ge=1)
    policy_name: str = Field(min_length=1, max_length=255)
    policy_wording_file: str | None = None
    rules: dict = Field(default_factory=dict)


class PolicyResponse(BaseModel):
    id: UUID
    policy_number: str
    uin: str
    version: int
    policy_name: str
    policy_wording_file: str | None
    rules: dict
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)