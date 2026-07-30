"""add explicit caller risk level"""

from alembic import op
import sqlalchemy as sa


revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("caller_result", sa.Column("risk_level", sa.String(8)))
    op.execute(
        """
        UPDATE caller_result
        SET risk_level = CASE label
            WHEN 'spam_sender' THEN 'high'
            WHEN 'normal_sender' THEN 'low'
            ELSE 'medium'
        END
        """
    )


def downgrade() -> None:
    op.drop_column("caller_result", "risk_level")
