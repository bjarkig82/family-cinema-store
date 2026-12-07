"""Persist independent position and continuity-loss watermarks."""
from alembic import op
import sqlalchemy as sa

revision = "0009_progress_evidence"
down_revision = "0008_progress_retention"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("cast_sessions", sa.Column("position_observed_at", sa.DateTime()))
    op.add_column("cast_sessions", sa.Column("loss_at", sa.DateTime()))
    # The old implementation did not distinguish last_updated from the
    # position's own timestamp. Do not carry that unverified evidence into
    # automatic deletion or resume. Preserve explicit manual marks only.
    op.execute("UPDATE cast_sessions SET watch_status=NULL, position=NULL, duration=NULL")
    op.execute("""UPDATE watch_progress SET status='unknown', position=NULL,
                duration=NULL, watched_at=NULL, observed_at=NULL WHERE manual=0""")
    op.execute("UPDATE watch_progress SET position=NULL, duration=NULL, observed_at=updated_at WHERE manual=1")


def downgrade():
    op.drop_column("cast_sessions", "loss_at")
    op.drop_column("cast_sessions", "position_observed_at")
