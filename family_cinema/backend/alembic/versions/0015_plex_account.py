"""Add the household Plex account connection."""
from alembic import op
import sqlalchemy as sa

revision = "0015_plex_account"
down_revision = "0014_personal_profiles"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "plex_account",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("client_id", sa.String(32), nullable=False),
        sa.Column("token_ciphertext", sa.LargeBinary(), nullable=True),
        sa.Column("reauthorization_required", sa.Boolean(), server_default=sa.false(), nullable=False),
        sa.CheckConstraint("id = 1", name="ck_plex_account_singleton"),
    )


def downgrade():
    if op.get_bind().execute(sa.text("SELECT 1 FROM plex_account WHERE token_ciphertext IS NOT NULL")).first():
        raise RuntimeError("Disconnect the Plex account before downgrading.")
    op.drop_table("plex_account")
