"""Index managed files and in-progress staging independently from disk paths."""
from alembic import op
import sqlalchemy as sa

revision = "0005_library"
down_revision = "0004_availability"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "library_items",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("root_id", sa.String(64), nullable=False),
        sa.Column("relative_path", sa.String(120), nullable=False),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("ref_json", sa.Text(), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column("protected", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(12), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("file_device", sa.Integer(), nullable=False),
        sa.Column("file_inode", sa.Integer(), nullable=False),
    )
    op.create_index("ix_library_items_root_id", "library_items", ["root_id"])


def downgrade():
    op.drop_table("library_items")
