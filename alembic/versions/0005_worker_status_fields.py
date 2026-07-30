"""worker status fields"""

from alembic import op
import sqlalchemy as sa


revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # daily_task columns
    op.add_column("daily_task", sa.Column("input_status", sa.String(16), nullable=False, server_default="open"))
    op.add_column("daily_task", sa.Column("nearline_status", sa.String(16), nullable=False, server_default="pending"))
    op.add_column("daily_task", sa.Column("day_end_status", sa.String(16), nullable=False, server_default="pending"))
    op.add_column("daily_task", sa.Column("last_receive_time", sa.DateTime()))
    op.add_column("daily_task", sa.Column("close_after_batch_no", sa.Integer()))
    op.add_column("daily_task", sa.Column("input_close_reason", sa.String(24)))
    op.add_column("daily_task", sa.Column("input_closed_at", sa.DateTime()))
    op.add_column("daily_task", sa.Column("nearline_locked_at", sa.DateTime()))
    op.add_column("daily_task", sa.Column("day_end_locked_at", sa.DateTime()))
    op.add_column("daily_task", sa.Column("nearline_error", sa.Text()))
    op.add_column("daily_task", sa.Column("day_end_error", sa.Text()))

    # import_batch columns
    op.add_column("import_batch", sa.Column("daily_batch_no", sa.Integer(), server_default="0"))
    op.add_column("import_batch", sa.Column("min_receive_time", sa.DateTime()))
    op.add_column("import_batch", sa.Column("max_receive_time", sa.DateTime()))
    op.add_column("import_batch", sa.Column("has_close_signal", sa.Boolean(), nullable=False, server_default=sa.text("0")))

    # Drop old index, create new one
    try:
        op.drop_index("idx_import_batch_pending", table_name="import_batch")
    except Exception:
        pass
    op.create_index("idx_import_batch_pending", "import_batch", ["task_date", "status", "daily_batch_no"])


def downgrade() -> None:
    try:
        op.drop_index("idx_import_batch_pending", table_name="import_batch")
    except Exception:
        pass
    op.create_index("idx_import_batch_pending", "import_batch", ["task_date", "status", "batch_no"])

    op.drop_column("import_batch", "has_close_signal")
    op.drop_column("import_batch", "max_receive_time")
    op.drop_column("import_batch", "min_receive_time")
    op.drop_column("import_batch", "daily_batch_no")

    op.drop_column("daily_task", "day_end_error")
    op.drop_column("daily_task", "nearline_error")
    op.drop_column("daily_task", "day_end_locked_at")
    op.drop_column("daily_task", "nearline_locked_at")
    op.drop_column("daily_task", "input_closed_at")
    op.drop_column("daily_task", "input_close_reason")
    op.drop_column("daily_task", "close_after_batch_no")
    op.drop_column("daily_task", "last_receive_time")
    op.drop_column("daily_task", "day_end_status")
    op.drop_column("daily_task", "nearline_status")
    op.drop_column("daily_task", "input_status")
