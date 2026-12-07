"""Bind preallocated manual upload IDs while preserving legacy records."""
from alembic import op
import sqlalchemy as sa

revision = "0010_manual_import"
down_revision = "0009_progress_evidence"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("library_items", sa.Column("manual_expected_size", sa.Integer(), nullable=True))


def downgrade():
    op.drop_column("library_items", "manual_expected_size")
