
import uuid
from datetime import datetime, timezone

from sqlalchemy import (
    DateTime,
    Integer,
    JSON,
    String,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.database import Base


class Policy(Base):
    __tablename__ = "policies"

    __table_args__ = (
        UniqueConstraint(
            "policy_number",
            "version",
            name="uq_policy_number_version",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )

    policy_number: Mapped[str] = mapped_column(String(100), index=True)

    uin: Mapped[str] = mapped_column(String(100), index=True)

    version: Mapped[int] = mapped_column(Integer, default=1)

    policy_name: Mapped[str] = mapped_column(String(255))

    policy_wording_file: Mapped[str | None] = mapped_column(String(500))

    rules: Mapped[dict] = mapped_column(JSON, default=dict)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
    )
