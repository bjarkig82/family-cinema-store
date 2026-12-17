"""Store the optional age limit on a Home Assistant profile."""
from alembic import op
import sqlalchemy as sa

revision = "0017_profile_age_limit"
down_revision = "0016_plex_cast_profile"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("household_profiles", sa.Column("age_limit", sa.Integer(), nullable=True))


def downgrade():
    op.drop_column("household_profiles", "age_limit")
