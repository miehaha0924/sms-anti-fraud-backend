"""persist normalized URL/domain host for sharing queries"""

from alembic import op
import sqlalchemy as sa


revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("sms_record", sa.Column("url_or_domain_host", sa.String(253)))
    op.create_index("idx_sms_url_host", "sms_record", ["task_date", "url_or_domain_host"])


def downgrade() -> None:
    op.drop_index("idx_sms_url_host", table_name="sms_record")
    op.drop_column("sms_record", "url_or_domain_host")
