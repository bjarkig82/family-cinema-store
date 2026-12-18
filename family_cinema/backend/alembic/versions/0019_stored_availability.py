"""Store the Plex library and Discover availability results."""
from alembic import op
import sqlalchemy as sa

revision = "0019_stored_availability"
down_revision = "0018_progress_source"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "plex_library_items",
        sa.Column("server_id", sa.String(128), nullable=False),
        sa.Column("rating_key", sa.String(20), nullable=False),
        sa.Column("section_key", sa.String(20), nullable=False),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("tmdb_id", sa.Integer(), nullable=True),
        sa.Column("imdb_id", sa.String(16), nullable=True),
        sa.Column("tvdb_id", sa.Integer(), nullable=True),
        sa.Column("synced_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("server_id", "rating_key"),
    )
    op.create_index("ix_plex_library_tmdb", "plex_library_items", ["kind", "tmdb_id"])
    op.create_index("ix_plex_library_imdb", "plex_library_items", ["kind", "imdb_id"])
    op.create_index("ix_plex_library_tvdb", "plex_library_items", ["kind", "tvdb_id"])
    op.create_table(
        "plex_library_sync",
        sa.Column("server_id", sa.String(128), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("token_revision", sa.String(64), nullable=False),
        sa.Column("status", sa.String(8), nullable=False),
        sa.Column("synced_at", sa.DateTime(), nullable=True),
        sa.Column("sections", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("server_id"),
    )
    op.create_table(
        "discover_availability",
        sa.Column("provider", sa.String(16), nullable=False),
        sa.Column("source_revision", sa.String(64), nullable=False),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("tmdb_id", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("included", sa.Boolean(), nullable=False),
        sa.Column("paid", sa.Boolean(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("last_seen", sa.DateTime(), nullable=True),
        sa.PrimaryKeyConstraint("provider", "source_revision", "kind", "tmdb_id"),
    )


def downgrade():
    op.drop_table("discover_availability")
    op.drop_table("plex_library_sync")
    op.drop_index("ix_plex_library_tvdb", table_name="plex_library_items")
    op.drop_index("ix_plex_library_imdb", table_name="plex_library_items")
    op.drop_index("ix_plex_library_tmdb", table_name="plex_library_items")
    op.drop_table("plex_library_items")
