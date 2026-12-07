"""Store read-only bindings for transferred library references."""
from alembic import op
import sqlalchemy as sa

revision = "0012_media_references"
down_revision = "0011_common_sense_media"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("library_items", sa.Column("reference_json", sa.Text(), nullable=True))


def downgrade():
    # An older app must never interpret an imported row as its own writable item.
    if op.get_bind().execute(sa.text(
        "SELECT 1 FROM library_items WHERE reference_json IS NOT NULL LIMIT 1"
    )).first():
        raise RuntimeError("Restore the pre-transfer database before downgrading.")
    op.drop_column("library_items", "reference_json")
