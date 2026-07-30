"""store standalone external statistical caller evidence"""

from alembic import op
import sqlalchemy as sa


revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "caller_external_evidence",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("task_date", sa.Date(), nullable=False),
        sa.Column("caller", sa.String(32), nullable=False),
        sa.Column("is_intermediate", sa.Boolean(), nullable=False, server_default="0"),
        sa.Column("judged_sms_total", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("risk_level", sa.String(8), nullable=False),
        sa.Column("category", sa.String(16)),
        sa.Column("confidence", sa.Float()),
        sa.Column("method", sa.String(16), nullable=False),
        sa.Column("evidence", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now()),
        sa.UniqueConstraint(
            "task_date", "caller", "is_intermediate",
            name="uq_external_evidence_date_caller_intermediate",
        ),
    )
    op.create_index(
        "idx_external_evidence_date",
        "caller_external_evidence",
        ["task_date", "is_intermediate"],
    )
    op.create_index(
        "idx_external_evidence_risk",
        "caller_external_evidence",
        ["task_date", "risk_level"],
    )


def downgrade() -> None:
    op.drop_index("idx_external_evidence_risk", table_name="caller_external_evidence")
    op.drop_index("idx_external_evidence_date", table_name="caller_external_evidence")
    op.drop_table("caller_external_evidence")
