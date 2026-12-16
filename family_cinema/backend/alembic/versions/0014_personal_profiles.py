"""Keep the Household archive and associate new Cast with a personal profile."""
from alembic import op
import sqlalchemy as sa

revision = "0014_personal_profiles"
down_revision = "0013_flixtor_account"
branch_labels = None
depends_on = None


def upgrade():
    with op.batch_alter_table("cast_sessions") as batch:
        batch.add_column(sa.Column("profile_id", sa.String(64), nullable=True))
        batch.create_foreign_key("fk_cast_profile", "household_profiles", ["profile_id"], ["id"])
    op.add_column("watch_progress", sa.Column("legacy_protection_cleared", sa.Boolean(),
                                              server_default=sa.false(), nullable=False))
    op.create_index("ix_watch_progress_ref_status", "watch_progress", ["ref_key", "status"])


def downgrade():
    bind = op.get_bind()
    if bind.execute(sa.text("SELECT 1 FROM household_profiles WHERE id != 'household' LIMIT 1")).first() or (
        bind.execute(sa.text("SELECT 1 FROM watch_progress WHERE legacy_protection_cleared LIMIT 1")).first()
    ):
        raise RuntimeError("Restore the pre-upgrade cold backup before downgrading profile data.")
    op.drop_index("ix_watch_progress_ref_status", table_name="watch_progress")
    op.drop_column("watch_progress", "legacy_protection_cleared")
    with op.batch_alter_table("cast_sessions") as batch:
        batch.drop_constraint("fk_cast_profile", type_="foreignkey")
        batch.drop_column("profile_id")
