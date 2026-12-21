"""Remember whether a profile auto-plays the next episode of a cast series."""
from alembic import op
import sqlalchemy as sa

revision = "0020_profile_autoplay"
down_revision = "0019_stored_availability"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("household_profiles", sa.Column(
        "autoplay_next_episode", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade():
    op.drop_column("household_profiles", "autoplay_next_episode")
