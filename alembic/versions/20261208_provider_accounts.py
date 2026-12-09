"""Add provider login accounts, sign-in sessions and credit attribution."""

from alembic import op
import sqlalchemy as sa

revision = "20261208_provider_accounts"
down_revision = "c27f640f9e11"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("providers", sa.Column("kind", sa.String(20), nullable=False, server_default="api_key"))
    op.create_table(
        "provider_accounts",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("provider_id", sa.String(36), sa.ForeignKey("providers.id", ondelete="CASCADE"), nullable=False),
        sa.Column("subject_hash", sa.String(64), nullable=False),
        sa.Column("label", sa.String(255), nullable=False),
        sa.Column("credentials", sa.Text()),
        sa.Column("model_names", sa.Text()),
        sa.Column("expires_at", sa.DateTime(timezone=True)),
        sa.Column("disconnected_at", sa.DateTime(timezone=True)),
        sa.Column("cooldown_until", sa.DateTime(timezone=True)),
        sa.Column("cooldown_reason", sa.String(20)),
        sa.Column("generation", sa.Integer(), nullable=False),
        sa.Column("refresh_lease", sa.String(36)),
        sa.Column("refresh_until", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("provider_id", "subject_hash"),
    )
    op.create_index("ix_provider_accounts_provider_id", "provider_accounts", ["provider_id"])
    op.create_table(
        "provider_account_sign_ins",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("provider_id", sa.String(36), sa.ForeignKey("providers.id", ondelete="CASCADE"), nullable=False),
        sa.Column("account_id", sa.String(36), sa.ForeignKey("provider_accounts.id", ondelete="CASCADE")),
        sa.Column("account_generation", sa.Integer()),
        sa.Column("actor_id", sa.String(36), nullable=False),
        sa.Column("state_hash", sa.String(64), nullable=False),
        sa.Column("exchange_context", sa.Text(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_provider_account_sign_ins_provider_id", "provider_account_sign_ins", ["provider_id"])
    op.create_index("ix_provider_account_sign_ins_expires_at", "provider_account_sign_ins", ["expires_at"])
    op.add_column("credit_usage", sa.Column("provider_account_id", sa.String(36)))
    op.create_foreign_key(
        "fk_credit_usage_provider_account", "credit_usage", "provider_accounts",
        ["provider_account_id"], ["id"], ondelete="SET NULL",
    )
    op.add_column("credit_usage", sa.Column("account_outcome", sa.String(20)))
    op.create_index(
        "ix_credit_usage_provider_account_created", "credit_usage",
        ["provider_id", "provider_account_id", "created_at"],
    )


def downgrade():
    op.drop_index("ix_credit_usage_provider_account_created", table_name="credit_usage")
    op.drop_column("credit_usage", "account_outcome")
    op.drop_constraint("fk_credit_usage_provider_account", "credit_usage", type_="foreignkey")
    op.drop_column("credit_usage", "provider_account_id")
    op.drop_table("provider_account_sign_ins")
    op.drop_table("provider_accounts")
    op.drop_column("providers", "kind")
