"""Regional availability observations and provider-wide retry windows."""
from alembic import op
import sqlalchemy as sa

revision = "0004_availability"
down_revision = "0003_ratings_watchlist"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "availability_cache",
        sa.Column("provider", sa.String(64), primary_key=True),
        sa.Column("ref_key", sa.String(128), primary_key=True),
        sa.Column("region", sa.String(2), primary_key=True),
        sa.Column("payload", sa.Text(), nullable=False),
    )
    op.create_table(
        "availability_throttle",
        sa.Column("provider", sa.String(64), primary_key=True),
        sa.Column("retry_at", sa.DateTime(), nullable=False),
    )


def downgrade():
    op.drop_table("availability_throttle")
    op.drop_table("availability_cache")
