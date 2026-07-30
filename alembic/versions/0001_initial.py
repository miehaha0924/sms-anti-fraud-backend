"""initial tables"""

from alembic import op
import sqlalchemy as sa

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table("daily_task", sa.Column("id", sa.Integer(), primary_key=True), sa.Column("task_date", sa.Date(), nullable=False, unique=True), sa.Column("status", sa.String(12), nullable=False, server_default="running"), sa.Column("scene_mode", sa.String(12), nullable=False), sa.Column("total_sms", sa.Integer(), server_default="0"), sa.Column("total_callers", sa.Integer(), server_default="0"), sa.Column("spam_callers", sa.Integer(), server_default="0"), sa.Column("started_at", sa.DateTime(), server_default=sa.func.now()), sa.Column("finished_at", sa.DateTime()))
    op.create_table("blacklist", sa.Column("id", sa.Integer(), primary_key=True), sa.Column("item_type", sa.String(8), nullable=False), sa.Column("item_value", sa.String(256), nullable=False), sa.Column("source", sa.String(32), sa.Column("created_at", sa.DateTime(), server_default=sa.func.now()), sa.UniqueConstraint("item_type", "item_value")))
    op.create_table("keyword_rule", sa.Column("id", sa.Integer(), primary_key=True), sa.Column("category", sa.String(16), nullable=False), sa.Column("keyword", sa.String(64), nullable=False), sa.Column("weight", sa.Float(), server_default="1"), sa.Column("is_regex", sa.Boolean(), server_default=sa.false()), sa.Column("enabled", sa.Boolean(), server_default=sa.true()), sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now()), sa.UniqueConstraint("category", "keyword"))
    op.create_table("combo_rule", sa.Column("id", sa.Integer(), primary_key=True), sa.Column("category", sa.String(16), nullable=False), sa.Column("keywords", sa.JSON(), nullable=False), sa.Column("bonus_weight", sa.Float(), server_default="1.5"), sa.Column("enabled", sa.Boolean(), server_default=sa.true()), sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now()))
    op.create_table("sms_record", sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True), sa.Column("task_date", sa.Date(), nullable=False), sa.Column("caller", sa.String(32), nullable=False), sa.Column("callee", sa.String(32), sa.Column("content", sa.Text(), sa.Column("receive_time", sa.DateTime(), sa.Column("content_hash", sa.String(32), sa.Column("sms_label", sa.String(12), sa.Column("sms_category", sa.String(16), sa.Column("created_at", sa.DateTime(), server_default=sa.func.now()))))))))
    op.create_index("idx_sms_task_date", "sms_record", ["task_date"])
    op.create_index("idx_sms_caller", "sms_record", ["task_date", "caller"])
    op.create_index("idx_sms_hash", "sms_record", ["content_hash"])
    op.create_table("caller_result", sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True), sa.Column("task_date", sa.Date(), nullable=False), sa.Column("caller", sa.String(32), nullable=False), sa.Column("label", sa.String(16), nullable=False), sa.Column("category", sa.String(16), sa.Column("confidence", sa.Float(), sa.Column("method", sa.String(16), nullable=False), sa.Column("reason", sa.Text(), sa.Column("profile", sa.JSON(), nullable=False), sa.Column("evidence", sa.JSON(), nullable=False), sa.Column("created_at", sa.DateTime(), server_default=sa.func.now()), sa.UniqueConstraint("task_date", "caller")))))
    op.create_index("idx_cr_date", "caller_result", ["task_date"])
    op.create_index("idx_cr_label", "caller_result", ["task_date", "label"])


def downgrade() -> None:
    for table in ("caller_result", "sms_record", "combo_rule", "keyword_rule", "blacklist", "daily_task"):
        op.drop_table(table)
