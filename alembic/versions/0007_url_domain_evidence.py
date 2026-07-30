"""url/domain evidence, obfuscation and URL blacklist support"""

from alembic import op
import sqlalchemy as sa


revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # MySQL cannot include TEXT columns in unique keys.
    # Drop the existing unique constraint (may already be gone from prior partial run),
    # alter item_value to Text, and skip recreating the unique constraint.
    try:
        op.execute("ALTER TABLE blacklist DROP INDEX item_type")
    except Exception:
        pass
    op.execute("ALTER TABLE blacklist MODIFY item_value TEXT NOT NULL")
    op.add_column("sms_record", sa.Column("url_or_domain", sa.Text()))
    op.add_column(
        "sms_record",
        sa.Column("url_or_domain_variants",
            sa.JSON(),
            nullable=False,
            server_default=sa.text("'[]'"),
        ),
    )
    op.add_column(
        "sms_record",
        sa.Column("url_is_obfuscated", sa.Boolean(), nullable=False, server_default=sa.false()),
    )
    op.add_column("sms_record", sa.Column("url_obfuscation_type", sa.String(128)))
    op.add_column(
        "sms_record",
        sa.Column("url_in_blacklist", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("sms_record", "url_in_blacklist")
    op.drop_column("sms_record", "url_obfuscation_type")
    op.drop_column("sms_record", "url_is_obfuscated")
    op.drop_column("sms_record", "url_or_domain_variants")
    op.drop_column("sms_record", "url_or_domain")
    op.execute("ALTER TABLE blacklist MODIFY item_value VARCHAR(256) NOT NULL")
