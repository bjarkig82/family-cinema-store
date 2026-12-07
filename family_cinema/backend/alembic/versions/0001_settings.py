"""Persistent application settings and provider keys."""
from alembic import op
import sqlalchemy as sa

revision = "0001_settings"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "app_settings",
        sa.Column("name", sa.String(64), primary_key=True),
        sa.Column("value", sa.Text(), nullable=False),
    )
    op.create_table(
        "provider_keys",
        sa.Column("provider", sa.String(64), primary_key=True),
        sa.Column("key", sa.Text(), nullable=False),
    )


def downgrade():
    op.drop_table("provider_keys")
    op.drop_table("app_settings")
