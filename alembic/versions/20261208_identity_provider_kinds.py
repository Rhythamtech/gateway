"""Allow one identity provider per issuer."""

from alembic import op
from sqlalchemy import text

revision = "20261208_identity_provider_kinds"
down_revision = "20261208_provider_accounts"
branch_labels = None
depends_on = None


def upgrade():
    op.create_index(
        "uq_providers_identity_kind",
        "providers",
        ["kind"],
        unique=True,
        postgresql_where=text("kind IN ('chatgpt_identity', 'google_identity')"),
    )


def downgrade():
    op.drop_index("uq_providers_identity_kind", table_name="providers")
