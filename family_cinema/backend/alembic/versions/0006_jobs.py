"""Persistent authorized acquisition requests and their publication identity."""
from alembic import op
import sqlalchemy as sa

revision = "0006_jobs"
down_revision = "0005_library"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "download_jobs",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("ref_json", sa.Text(), nullable=False),
        sa.Column("source_id", sa.String(64), nullable=False),
        sa.Column("intent", sa.String(20), nullable=False),
        sa.Column("status", sa.String(12), nullable=False),
        sa.Column("received_bytes", sa.Integer(), nullable=False),
        sa.Column("expected_bytes", sa.Integer()),
        sa.Column("error", sa.String(160)),
        sa.Column("library_item_id", sa.String(32)),
        sa.Column("stage_id", sa.String(32)),
        sa.Column("root_id", sa.String(64), nullable=False),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("mime", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_download_jobs_status", "download_jobs", ["status"])


def downgrade():
    op.drop_table("download_jobs")
