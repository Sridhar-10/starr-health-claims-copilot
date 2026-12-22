
import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    DateTime,
    ForeignKey,
    JSON,
    String,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.database import Base


class ClaimDocument(Base):
    __tablename__ = "claim_documents"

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

    filename: Mapped[str] = mapped_column(String(255))

    file_path: Mapped[str] = mapped_column(String(1000))

    document_type: Mapped[str | None] = mapped_column(String(100))

    sha256: Mapped[str | None] = mapped_column(String(64), index=True)

    mime_type: Mapped[str | None] = mapped_column(String(100))

    processing_status: Mapped[str] = mapped_column(
        String(50), default="pending"
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
    )

    claim = relationship("Claim", back_populates="documents")

    extraction = relationship(
        "Extraction",
        back_populates="document",
        uselist=False,
        cascade="all, delete-orphan",
    )


class Extraction(Base):
    __tablename__ = "extractions"

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )

    document_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("claim_documents.id", ondelete="CASCADE"),
        unique=True,
    )

    extracted_data: Mapped[dict] = mapped_column(JSON, default=dict)

    extraction_method: Mapped[str | None] = mapped_column(String(100))

    confidence_score: Mapped[float | None]

    document = relationship("ClaimDocument", back_populates="extraction")
