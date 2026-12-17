"""Record the playback source of new watch checkpoints."""
from alembic import op
import sqlalchemy as sa

revision = "0018_progress_source"
down_revision = "0017_profile_age_limit"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("watch_progress", sa.Column("source", sa.String(12), nullable=True))


def downgrade():
    op.drop_column("watch_progress", "source")
