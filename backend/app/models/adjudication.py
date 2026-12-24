
import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    DateTime,
    ForeignKey,
    JSON,
    Numeric,
    String,
    Text,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base


class Adjudication(Base):
    __tablename__ = "adjudications"

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )

    claim_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("claims.id", ondelete="CASCADE"),
        index=True,
    )

    decision: Mapped[str] = mapped_column(String(50))

    billed_amount: Mapped[float] = mapped_column(Numeric(12, 2))

    payable_amount: Mapped[float] = mapped_column(Numeric(12, 2))

    explanation: Mapped[str] = mapped_column(Text)

    evidence: Mapped[list] = mapped_column(JSON, default=list)

    rules_applied: Mapped[list] = mapped_column(JSON, default=list)

    # --- added by migration d1a7c3e9b2f4 -------------------------------
    status: Mapped[str | None] = mapped_column(String(50))

    # "engine" for deterministic runs, "officer" for manual resolutions.
    source: Mapped[str] = mapped_column(
        String(30), default="engine", server_default="engine"
    )

    calculation: Mapped[dict | None] = mapped_column(JSON)

    review_reasons: Mapped[list | None] = mapped_column(JSON)

    assumptions: Mapped[list | None] = mapped_column(JSON)

    engine_version: Mapped[str | None] = mapped_column(String(20))

    # Content fingerprint of the bill, used to detect re-submitted bills.
    bill_fingerprint: Mapped[str | None] = mapped_column(
        String(64), index=True
    )

    supersedes_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("adjudications.id", ondelete="SET NULL"),
    )

    # SOAP submission state, persisted *before* the call so a crash or
    # timeout can be retried with the same RequestId (idempotent).
    soap_request_id: Mapped[str | None] = mapped_column(
        String(100), unique=True
    )
    soap_reference_number: Mapped[str | None] = mapped_column(String(100))
    soap_status: Mapped[str | None] = mapped_column(String(50))
    soap_response: Mapped[dict | None] = mapped_column(JSON)
    soap_submitted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
    )

    claim = relationship("Claim", back_populates="adjudications")


class FraudFlag(Base):
    __tablename__ = "fraud_flags"

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )

    claim_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("claims.id", ondelete="CASCADE"),
        index=True,
    )

    flag_type: Mapped[str] = mapped_column(String(100))

    severity: Mapped[str] = mapped_column(String(50))

    description: Mapped[str] = mapped_column(Text)

    evidence: Mapped[dict] = mapped_column(JSON, default=dict)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
    )

    claim = relationship("Claim", back_populates="fraud_flags")
