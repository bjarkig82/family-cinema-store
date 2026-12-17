"""Bind Plex casting to an explicitly authorized Home Assistant account."""
from alembic import op
import sqlalchemy as sa

revision = "0016_plex_cast_profile"
down_revision = "0015_plex_account"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("plex_account", sa.Column("cast_profile_id", sa.String(64), nullable=True))


def downgrade():
    op.drop_column("plex_account", "cast_profile_id")
