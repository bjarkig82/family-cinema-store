"""Add the stored copy of the Jellyfin library."""
from alembic import op
import sqlalchemy as sa

revision = "0022_jellyfin_library"
down_revision = "0021_jellyfin_account"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "jellyfin_library_items",
        sa.Column("item_id", sa.String(32), primary_key=True),
        sa.Column("library", sa.String(120), nullable=False),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("tmdb_id", sa.Integer(), nullable=True),
        sa.Column("imdb_id", sa.String(16), nullable=True),
        sa.Column("tvdb_id", sa.Integer(), nullable=True),
        sa.Column("synced_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_jellyfin_library_tmdb", "jellyfin_library_items", ["kind", "tmdb_id"])
    op.create_index("ix_jellyfin_library_imdb", "jellyfin_library_items", ["kind", "imdb_id"])
    op.create_index("ix_jellyfin_library_tvdb", "jellyfin_library_items", ["kind", "tvdb_id"])
    op.create_table(
        "jellyfin_library_sync",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("server_id", sa.String(64), nullable=False),
        sa.Column("token_revision", sa.String(64), nullable=False),
        sa.Column("status", sa.String(8), nullable=False),
        sa.Column("synced_at", sa.DateTime(), nullable=True),
    )


def downgrade():
    op.drop_table("jellyfin_library_sync")
    op.drop_table("jellyfin_library_items")
