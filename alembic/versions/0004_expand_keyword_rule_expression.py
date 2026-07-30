"""expand keyword_rule.keyword to support multi-word AND/OR expressions"""

from alembic import op
import sqlalchemy as sa

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.alter_column(
        "keyword_rule",
        "keyword",
        existing_type=sa.String(64),
        type_=sa.String(512),
        existing_nullable=False,
    )


def downgrade() -> None:
    op.alter_column(
        "keyword_rule",
        "keyword",
        existing_type=sa.String(512),
        type_=sa.String(64),
        existing_nullable=False,
    )
