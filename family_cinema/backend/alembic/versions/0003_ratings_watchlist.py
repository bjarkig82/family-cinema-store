"""Independent ratings cache and durable typed household watchlist."""
from alembic import op
import sqlalchemy as sa

revision = "0003_ratings_watchlist"
down_revision = "0002_catalogue_profile"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "rating_cache",
        sa.Column("source", sa.String(64), primary_key=True),
        sa.Column("ref_key", sa.String(128), primary_key=True),
        sa.Column("version", sa.String(128), nullable=False),
        sa.Column("payload", sa.Text(), nullable=False),
        sa.Column("fetched_at", sa.DateTime(), nullable=False),
    )
    op.create_table(
        "watchlist",
        sa.Column("profile_id", sa.String(64), sa.ForeignKey("household_profiles.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("kind", sa.String(5), primary_key=True),
        sa.Column("tmdb_id", sa.Integer(), primary_key=True),
        sa.Column("payload", sa.Text(), nullable=False),
        sa.Column("saved_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("kind IN ('movie', 'tv')", name="watchlist_title_kind"),
        sa.CheckConstraint("tmdb_id > 0", name="watchlist_positive_tmdb_id"),
    )


def downgrade():
    op.drop_table("watchlist")
    op.drop_table("rating_cache")
