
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
