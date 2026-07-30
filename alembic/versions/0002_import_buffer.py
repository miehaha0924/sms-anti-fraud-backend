"""import buffer tables"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "import_file",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("task_date", sa.Date(), nullable=False),
        sa.Column("source_path", sa.Text(), nullable=False),
        sa.Column("filename", sa.Text(), nullable=False),
        sa.Column("file_sha256", sa.String(64), nullable=False),
        sa.Column("encoding", sa.String(24), nullable=False),
        sa.Column("delimiter", sa.String(8), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("total_rows", sa.Integer(), server_default="0"),
        sa.Column("valid_rows", sa.Integer(), server_default="0"),
        sa.Column("invalid_rows", sa.Integer(), server_default="0"),
        sa.Column("error_summary", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now()),
        sa.Column("imported_at", sa.DateTime()),
        sa.UniqueConstraint("file_sha256"),
    )
    op.create_table(
        "import_batch",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("file_id", sa.BigInteger(), sa.ForeignKey("import_file.id"), nullable=False),
        sa.Column("task_date", sa.Date(), nullable=False),
        sa.Column("batch_no", sa.Integer(), nullable=False),
        sa.Column("window_start", sa.DateTime()),
        sa.Column("window_end", sa.DateTime()),
        sa.Column("row_count", sa.Integer(), server_default="0"),
        sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("locked_at", sa.DateTime()),
        sa.Column("retry_count", sa.Integer(), server_default="0"),
        sa.Column("error_message", sa.Text()),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now()),
        sa.Column("processed_at", sa.DateTime()),
    )
    op.create_index("idx_import_batch_pending", "import_batch", ["task_date", "status", "batch_no"])
    op.create_table(
        "raw_sms_record",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("file_id", sa.BigInteger(), sa.ForeignKey("import_file.id"), nullable=False),
        sa.Column("batch_id", sa.BigInteger(), sa.ForeignKey("import_batch.id"), nullable=False),
        sa.Column("row_no", sa.Integer(), nullable=False),
        sa.Column("caller", sa.String(32), nullable=False),
        sa.Column("callee", sa.String(32)),
        sa.Column("content", sa.Text()),
        sa.Column("receive_time", sa.DateTime()),
        sa.Column("raw_payload", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("parse_error", sa.Text()),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now()),
        sa.Column("processed_at", sa.DateTime()),
    )
    op.create_index("idx_raw_sms_batch", "raw_sms_record", ["batch_id", "status"])
    op.create_index("idx_raw_sms_file", "raw_sms_record", ["file_id"])


def downgrade() -> None:
    op.drop_index("idx_raw_sms_file", "raw_sms_record")
    op.drop_index("idx_raw_sms_batch", "raw_sms_record")
    op.drop_table("raw_sms_record")
    op.drop_index("idx_import_batch_pending", "import_batch")
    op.drop_table("import_batch")
    op.drop_table("import_file")
