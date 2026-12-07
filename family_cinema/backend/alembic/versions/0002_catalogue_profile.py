"""Typed metadata cache and default household profile."""
from alembic import op
import sqlalchemy as sa

revision = "0002_catalogue_profile"
down_revision = "0001_settings"
branch_labels = None
depends_on = None


def upgrade():
    profiles = op.create_table(
        "household_profiles",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("name", sa.String(100), nullable=False),
    )
    op.bulk_insert(profiles, [{"id": "household", "name": "Household"}])
    op.create_table(
        "catalogue_details",
        sa.Column("provider", sa.String(64), primary_key=True),
        sa.Column("kind", sa.String(5), primary_key=True),
        sa.Column("tmdb_id", sa.Integer(), primary_key=True),
        sa.Column("payload", sa.Text(), nullable=False),
        sa.Column("fetched_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("kind IN ('movie', 'tv')", name="catalogue_title_kind"),
        sa.CheckConstraint("tmdb_id > 0", name="catalogue_positive_tmdb_id"),
    )


def downgrade():
    op.drop_table("catalogue_details")
    op.drop_table("household_profiles")
