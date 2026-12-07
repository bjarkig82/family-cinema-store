"""Store the minimum review data needed for Common Sense Media guidance."""
from alembic import op
import sqlalchemy as sa

revision = "0011_common_sense_media"
down_revision = "0010_manual_import"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "common_sense_reviews",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("kind", sa.String(5), nullable=False),
        sa.Column("title_key", sa.Text(), nullable=False),
        sa.Column("release_year", sa.Integer(), nullable=True),
        sa.Column("updated", sa.Integer(), nullable=False),
        sa.Column("imdb_id", sa.String(32), nullable=True),
        sa.Column("tmdb_id", sa.Integer(), nullable=True),
        sa.Column("payload", sa.Text(), nullable=False),
    )
    for field in ("imdb_id", "tmdb_id"):
        op.create_index(f"ix_common_sense_reviews_{field}", "common_sense_reviews", ["kind", field])
    op.create_index("ix_common_sense_reviews_title", "common_sense_reviews", ["kind", "title_key", "release_year"])


def downgrade():
    op.drop_table("common_sense_reviews")
