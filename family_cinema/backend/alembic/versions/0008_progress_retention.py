"""Household progress checkpoints and manual watch state."""
from alembic import op
import sqlalchemy as sa

revision = "0008_progress_retention"
down_revision = "0007_playback"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("cast_sessions", sa.Column("watch_status", sa.String(12)))
    op.create_table("watch_progress",
        sa.Column("profile_id", sa.String(64), sa.ForeignKey("household_profiles.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("ref_key", sa.String(128), primary_key=True),
        sa.Column("position", sa.Double()),
        sa.Column("duration", sa.Double()),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("watched_at", sa.DateTime()),
        sa.Column("manual", sa.Boolean(), nullable=False),
        sa.Column("observed_at", sa.DateTime()),
    )


def downgrade():
    op.drop_table("watch_progress")
    op.drop_column("cast_sessions", "watch_status")
