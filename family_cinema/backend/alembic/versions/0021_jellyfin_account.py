"""Add the household Jellyfin account connection."""
from alembic import op
import sqlalchemy as sa

revision = "0021_jellyfin_account"
down_revision = "0020_profile_autoplay"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "jellyfin_account",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("device_id", sa.String(32), nullable=False),
        sa.Column("server_url", sa.String(2048), nullable=True),
        sa.Column("browser_url", sa.String(2048), nullable=True),
        sa.Column("server_id", sa.String(64), nullable=True),
        sa.Column("server_name", sa.String(120), nullable=True),
        sa.Column("server_version", sa.String(32), nullable=True),
        sa.Column("user_id", sa.String(64), nullable=True),
        sa.Column("user_name", sa.String(120), nullable=True),
        sa.Column("token_ciphertext", sa.LargeBinary(), nullable=True),
        sa.Column("reauthorization_required", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("administrator", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.Column("transcoding_allowed", sa.Boolean(), server_default=sa.true(), nullable=False),
        sa.Column("checked_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint("id = 1", name="ck_jellyfin_account_singleton"),
    )


def downgrade():
    op.drop_table("jellyfin_account")
