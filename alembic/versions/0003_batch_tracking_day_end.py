"""batch tracking and day-end analysis tables"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("sms_record", sa.Column("raw_record_id", sa.BigInteger()))
    op.add_column("sms_record", sa.Column("batch_id", sa.BigInteger()))
    op.add_column("sms_record", sa.Column("processed_at", sa.DateTime()))
    op.add_column("sms_record", sa.Column("sms_method", sa.String(16)))
    op.add_column("sms_record", sa.Column("sms_reason_code", sa.String(48)))
    op.create_foreign_key("fk_sms_record_raw_record", "sms_record", "raw_sms_record", ["raw_record_id"], ["id"])
    op.create_foreign_key("fk_sms_record_batch", "sms_record", "import_batch", ["batch_id"], ["id"])
    op.create_unique_constraint("uq_sms_record_raw_record_id", "sms_record", ["raw_record_id"])
    op.create_index("idx_sms_batch", "sms_record", ["batch_id"])

    op.create_table(
        "day_end_diff",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("task_date", sa.Date(), nullable=False),
        sa.Column("caller", sa.String(32), nullable=False),
        sa.Column("rule_label", sa.String(16), nullable=False),
        sa.Column("rule_category", sa.String(16)),
        sa.Column("rule_reason", sa.Text()),
        sa.Column("llm_label", sa.String(16)),
        sa.Column("llm_category", sa.String(16)),
        sa.Column("llm_confidence", sa.Float()),
        sa.Column("llm_reason", sa.Text()),
        sa.Column("diff_type", sa.String(24), nullable=False),
        sa.Column("miss_reason", sa.String(32)),
        sa.Column("evidence_snapshot", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now()),
    )
    op.create_index("idx_day_end_diff_date", "day_end_diff", ["task_date"])
    op.create_index("idx_day_end_diff_type", "day_end_diff", ["task_date", "diff_type"])

    op.create_table(
        "candidate_rule",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("task_date", sa.Date(), nullable=False),
        sa.Column("rule_type", sa.String(16), nullable=False),
        sa.Column("rule_payload", sa.JSON(), nullable=False),
        sa.Column("generated_by", sa.String(16), nullable=False),
        sa.Column("source_diff_ids", sa.JSON(), nullable=False),
        sa.Column("validation_status", sa.String(16), nullable=False, server_default="draft"),
        sa.Column("simulation_result", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(), server_default=sa.func.now()),
    )
    op.create_index("idx_candidate_rule_date", "candidate_rule", ["task_date"])
    op.create_index("idx_candidate_rule_status", "candidate_rule", ["task_date", "validation_status"])

    op.create_table(
        "fraud_cluster",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("task_date", sa.Date(), nullable=False),
        sa.Column("cluster_key_type", sa.String(32), nullable=False),
        sa.Column("cluster_key_value", sa.String(256), nullable=False),
        sa.Column("caller_count", sa.Integer(), server_default="0"),
        sa.Column("sms_count", sa.Integer(), server_default="0"),
        sa.Column("representative_contents", sa.JSON(), nullable=False),
        sa.Column("related_entities", sa.JSON(), nullable=False),
        sa.Column("risk_reason", sa.Text()),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now()),
    )
    op.create_index("idx_fraud_cluster_date", "fraud_cluster", ["task_date"])
    op.create_index(
        "idx_fraud_cluster_key",
        "fraud_cluster",
        ["task_date", "cluster_key_type", "cluster_key_value"],
    )

    op.create_table(
        "blacklist_traceback",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("blacklist_id", sa.Integer(), sa.ForeignKey("blacklist.id"), nullable=False),
        sa.Column("task_date", sa.Date(), nullable=False),
        sa.Column("hit_type", sa.String(16), nullable=False),
        sa.Column("hit_value", sa.String(256), nullable=False),
        sa.Column("matched_sms_count", sa.Integer(), server_default="0"),
        sa.Column("matched_caller_count", sa.Integer(), server_default="0"),
        sa.Column("sample_sms_ids", sa.JSON(), nullable=False),
        sa.Column("action", sa.String(24), nullable=False, server_default="trace_only"),
        sa.Column("created_at", sa.DateTime(), server_default=sa.func.now()),
    )
    op.create_index("idx_blacklist_traceback_date", "blacklist_traceback", ["task_date"])
    op.create_index("idx_blacklist_traceback_hit", "blacklist_traceback", ["hit_type", "hit_value"])


def downgrade() -> None:
    op.drop_index("idx_blacklist_traceback_hit", "blacklist_traceback")
    op.drop_index("idx_blacklist_traceback_date", "blacklist_traceback")
    op.drop_table("blacklist_traceback")
    op.drop_index("idx_fraud_cluster_key", "fraud_cluster")
    op.drop_index("idx_fraud_cluster_date", "fraud_cluster")
    op.drop_table("fraud_cluster")
    op.drop_index("idx_candidate_rule_status", "candidate_rule")
    op.drop_index("idx_candidate_rule_date", "candidate_rule")
    op.drop_table("candidate_rule")
    op.drop_index("idx_day_end_diff_type", "day_end_diff")
    op.drop_index("idx_day_end_diff_date", "day_end_diff")
    op.drop_table("day_end_diff")

    op.drop_index("idx_sms_batch", "sms_record")
    op.drop_constraint("uq_sms_record_raw_record_id", "sms_record", type_="unique")
    op.drop_constraint("fk_sms_record_batch", "sms_record", type_="foreignkey")
    op.drop_constraint("fk_sms_record_raw_record", "sms_record", type_="foreignkey")
    op.drop_column("sms_record", "sms_reason_code")
    op.drop_column("sms_record", "sms_method")
    op.drop_column("sms_record", "processed_at")
    op.drop_column("sms_record", "batch_id")
    op.drop_column("sms_record", "raw_record_id")
