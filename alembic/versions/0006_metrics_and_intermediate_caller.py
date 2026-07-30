"""batch/day-end timing, llm call log, intermediate caller results"""

from alembic import op
import sqlalchemy as sa

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 批次处理耗时（毫秒）
    op.add_column("import_batch", sa.Column("processing_elapsed_ms", sa.Integer()))

    # 日终起止与耗时
    op.add_column("daily_task", sa.Column("day_end_started_at", sa.DateTime()))
    op.add_column("daily_task", sa.Column("day_end_finished_at", sa.DateTime()))
    op.add_column("daily_task", sa.Column("day_end_elapsed_ms", sa.Integer()))

    # 号码结果区分中间阈值研判与日终最终结果
    op.add_column(
        "caller_result",
        sa.Column("is_intermediate", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column("caller_result", sa.Column("judged_sms_total", sa.Integer()))
    # MySQL auto-names multi-column unique constraints after the first column;
    # use raw SQL with IF EXISTS for portability.
    op.execute("ALTER TABLE caller_result DROP INDEX IF EXISTS task_date")
    op.create_unique_constraint(
        "uq_caller_result_date_caller_intermediate",
        "caller_result",
        ["task_date", "caller", "is_intermediate"],
    )
    op.create_index(
        "idx_cr_intermediate",
        "caller_result",
        ["task_date", "is_intermediate"],
    )

    # 大模型调用日志
    op.create_table(
        "llm_call_log",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("task_date", sa.Date()),
        sa.Column("batch_id", sa.BigInteger()),
        sa.Column("scope", sa.String(24), nullable=False),
        sa.Column("caller", sa.String(32)),
        sa.Column("content_hash", sa.String(32)),
        sa.Column("model", sa.String(128)),
        sa.Column("prompt_chars", sa.Integer()),
        sa.Column("response_chars", sa.Integer()),
        sa.Column("prompt_tokens", sa.Integer()),
        sa.Column("completion_tokens", sa.Integer()),
        sa.Column("total_tokens", sa.Integer()),
        sa.Column("elapsed_ms", sa.Integer()),
        sa.Column("attempt", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("method", sa.String(24)),
        sa.Column("error", sa.Text()),
        sa.Column("prompt_excerpt", sa.Text()),
        sa.Column("response_excerpt", sa.Text()),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now()),
    )
    op.create_index("idx_llm_call_log_date", "llm_call_log", ["task_date"])
    op.create_index("idx_llm_call_log_batch", "llm_call_log", ["batch_id"])
    op.create_index("idx_llm_call_log_scope", "llm_call_log", ["scope", "status"])


def downgrade() -> None:
    op.drop_index("idx_llm_call_log_scope", table_name="llm_call_log")
    op.drop_index("idx_llm_call_log_batch", table_name="llm_call_log")
    op.drop_index("idx_llm_call_log_date", table_name="llm_call_log")
    op.drop_table("llm_call_log")

    op.drop_index("idx_cr_intermediate", table_name="caller_result")
    op.drop_constraint("uq_caller_result_date_caller_intermediate", "caller_result", type_="unique")
    op.drop_column("caller_result", "judged_sms_total")
    op.drop_column("caller_result", "is_intermediate")
    op.create_unique_constraint("uq_caller_result_date_caller", "caller_result", ["task_date", "caller"])

    op.drop_column("daily_task", "day_end_elapsed_ms")
    op.drop_column("daily_task", "day_end_finished_at")
    op.drop_column("daily_task", "day_end_started_at")

    op.drop_column("import_batch", "processing_elapsed_ms")
