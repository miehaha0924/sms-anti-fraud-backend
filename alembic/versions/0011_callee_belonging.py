"""add callee belonging columns on sms_record"""

from alembic import op
import sqlalchemy as sa


revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("sms_record", sa.Column("callee_province", sa.String(length=32), nullable=True))
    op.add_column("sms_record", sa.Column("callee_city", sa.String(length=32), nullable=True))
    op.add_column("sms_record", sa.Column("callee_carrier", sa.String(length=32), nullable=True))
    op.add_column("sms_record", sa.Column("callee_number_type", sa.String(length=16), nullable=True))
    op.create_index("idx_sms_callee_city", "sms_record", ["task_date", "callee_city"])


def downgrade() -> None:
    op.drop_index("idx_sms_callee_city", table_name="sms_record")
    op.drop_column("sms_record", "callee_number_type")
    op.drop_column("sms_record", "callee_carrier")
    op.drop_column("sms_record", "callee_city")
    op.drop_column("sms_record", "callee_province")
