"""store display-only daily fraud cluster judgments"""

from alembic import op
import sqlalchemy as sa


revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Use raw SQL for JSON column as MySQL doesn't allow DEFAULT on JSON columns
    op.execute("ALTER TABLE fraud_cluster ADD COLUMN judgment JSON NOT NULL")
    op.add_column(
        "fraud_cluster",
        sa.Column("action", sa.String(length=24), nullable=False, server_default="display_only"),
    )
    op.execute(
        """
        UPDATE fraud_cluster
        SET judgment = JSON_OBJECT(
            'label', 'legacy_unassessed',
            'priority', 'low',
            'confidence', 0,
            'method', 'legacy',
            'reason', '迁移前关联簇，需重跑当日日终后生成独立窝点研判',
            'disposition', 'display_only',
            'affects_caller_result', false
        )
        WHERE JSON_EXTRACT(judgment, '$.label') IS NULL OR judgment = '{}' OR judgment = 'null'
        """
    )


def downgrade() -> None:
    op.drop_column("fraud_cluster", "action")
    op.execute("ALTER TABLE fraud_cluster DROP COLUMN judgment")
