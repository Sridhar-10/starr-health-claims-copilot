"""adjudication engine columns, soap submission state, processing jobs

Additive only: new nullable columns, one new table.  No existing data is
modified or dropped.

Revision ID: d1a7c3e9b2f4
Revises: c5ab56c4ef3c
Create Date: 2026-12-23 19:00:00.000000
"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


revision: str = "d1a7c3e9b2f4"
down_revision: Union[str, Sequence[str], None] = "c5ab56c4ef3c"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # --- adjudications -------------------------------------------------
    op.add_column("adjudications", sa.Column("status", sa.String(50), nullable=True))
    op.add_column(
        "adjudications",
        sa.Column("source", sa.String(30), nullable=False, server_default="engine"),
    )
    op.add_column("adjudications", sa.Column("calculation", sa.JSON(), nullable=True))
    op.add_column("adjudications", sa.Column("review_reasons", sa.JSON(), nullable=True))
    op.add_column("adjudications", sa.Column("assumptions", sa.JSON(), nullable=True))
    op.add_column("adjudications", sa.Column("engine_version", sa.String(20), nullable=True))
    op.add_column("adjudications", sa.Column("bill_fingerprint", sa.String(64), nullable=True))
    op.add_column("adjudications", sa.Column("supersedes_id", sa.Uuid(), nullable=True))
    op.add_column("adjudications", sa.Column("soap_request_id", sa.String(100), nullable=True))
    op.add_column("adjudications", sa.Column("soap_reference_number", sa.String(100), nullable=True))
    op.add_column("adjudications", sa.Column("soap_status", sa.String(50), nullable=True))
    op.add_column("adjudications", sa.Column("soap_response", sa.JSON(), nullable=True))
    op.add_column(
        "adjudications",
        sa.Column("soap_submitted_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        op.f("ix_adjudications_bill_fingerprint"),
        "adjudications",
        ["bill_fingerprint"],
        unique=False,
    )
    op.create_unique_constraint(
        "uq_adjudications_soap_request_id", "adjudications", ["soap_request_id"]
    )
    op.create_foreign_key(
        "fk_adjudications_supersedes_id",
        "adjudications",
        "adjudications",
        ["supersedes_id"],
        ["id"],
        ondelete="SET NULL",
    )

    # --- claims --------------------------------------------------------
    op.add_column("claims", sa.Column("network_declared", sa.Boolean(), nullable=True))
    op.add_column("claims", sa.Column("hospital_name", sa.String(255), nullable=True))

    # --- processing_jobs -----------------------------------------------
    op.create_table(
        "processing_jobs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("claim_number", sa.String(100), nullable=False),
        sa.Column("claim_id", sa.Uuid(), nullable=True),
        sa.Column("status", sa.String(30), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["claim_id"], ["claims.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_processing_jobs_claim_number"), "processing_jobs", ["claim_number"])
    op.create_index(op.f("ix_processing_jobs_status"), "processing_jobs", ["status"])


def downgrade() -> None:
    op.drop_index(op.f("ix_processing_jobs_status"), table_name="processing_jobs")
    op.drop_index(op.f("ix_processing_jobs_claim_number"), table_name="processing_jobs")
    op.drop_table("processing_jobs")

    op.drop_column("claims", "hospital_name")
    op.drop_column("claims", "network_declared")

    op.drop_constraint("fk_adjudications_supersedes_id", "adjudications", type_="foreignkey")
    op.drop_constraint("uq_adjudications_soap_request_id", "adjudications", type_="unique")
    op.drop_index(op.f("ix_adjudications_bill_fingerprint"), table_name="adjudications")
    for column in (
        "soap_submitted_at", "soap_response", "soap_status", "soap_reference_number",
        "soap_request_id", "supersedes_id", "bill_fingerprint", "engine_version",
        "assumptions", "review_reasons", "calculation", "source", "status",
    ):
        op.drop_column("adjudications", column)
