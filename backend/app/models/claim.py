
import uuid
from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, Numeric, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy import Uuid

from app.core.database import Base


class Claim(Base):
    __tablename__ = "claims"

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )

    claim_number: Mapped[str] = mapped_column(
        String(100), unique=True, index=True
    )

    policy_number: Mapped[str] = mapped_column(
        String(100), index=True
    )

    patient_name: Mapped[str | None] = mapped_column(String(255))
    patient_age: Mapped[int | None]

    diagnosis: Mapped[str | None] = mapped_column(Text)

    admission_date: Mapped[datetime | None] = mapped_column(DateTime)
    discharge_date: Mapped[datetime | None] = mapped_column(DateTime)

    billed_amount: Mapped[float | None] = mapped_column(Numeric(12, 2))

    # Declared by the submitter; informational (the wording attaches no
    # payout rule to network status).
    network_declared: Mapped[bool | None] = mapped_column(Boolean)

    hospital_name: Mapped[str | None] = mapped_column(String(255))

    status: Mapped[str] = mapped_column(
        String(50), default="received", index=True
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
    )

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    documents = relationship(
        "ClaimDocument",
        back_populates="claim",
        cascade="all, delete-orphan",
    )

    adjudications = relationship(
        "Adjudication",
        back_populates="claim",
        cascade="all, delete-orphan",
    )

    fraud_flags = relationship(
        "FraudFlag",
        back_populates="claim",
        cascade="all, delete-orphan",
    )
