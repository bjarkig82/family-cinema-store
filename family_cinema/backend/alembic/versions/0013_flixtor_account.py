"""Add encrypted Flixtor account settings."""
from alembic import op
import sqlalchemy as sa

revision = "0013_flixtor_account"
down_revision = "0012_media_references"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "flixtor_account",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("email", sa.String(254), nullable=False),
        sa.Column("password_ciphertext", sa.LargeBinary(), nullable=False),
        sa.Column("last_successful_connection_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("id = 1", name="ck_flixtor_account_singleton"),
    )


def downgrade():
    if op.get_bind().execute(sa.text("SELECT 1 FROM flixtor_account LIMIT 1")).first():
        raise RuntimeError("Remove the saved Flixtor account before downgrading.")
    op.drop_table("flixtor_account")
