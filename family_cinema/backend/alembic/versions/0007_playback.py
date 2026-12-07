"""Persist exact managed playback session identity and uncertain state."""
from alembic import op
import sqlalchemy as sa

revision = '0007_playback'
down_revision = '0006_jobs'
branch_labels = None
depends_on = None


def upgrade():
    op.create_table('cast_sessions',
        sa.Column('id',sa.String(32),primary_key=True),
        sa.Column('item_id',sa.String(32)),
        sa.Column('job_id',sa.String(32)),
        sa.Column('receiver_id',sa.String(255),nullable=False),
        sa.Column('registry_id',sa.String(255),nullable=False),
        sa.Column('ref_json',sa.Text(),nullable=False),
        sa.Column('media_id',sa.String(255)),
        sa.Column('origins_json',sa.Text(),nullable=False),
        sa.Column('status',sa.String(12),nullable=False),
        sa.Column('active',sa.Boolean(),nullable=False),
        sa.Column('started_at',sa.DateTime()),
        sa.Column('position',sa.Double()),
        sa.Column('duration',sa.Double()),
        sa.Column('reason',sa.String(200)),
        sa.Column('created_at',sa.DateTime(),nullable=False),
        sa.Column('updated_at',sa.DateTime(),nullable=False),
        sa.Column('observed_at',sa.DateTime()),
    )
    op.create_index('ix_cast_sessions_item_id','cast_sessions',['item_id'])
    op.create_index('ix_cast_sessions_receiver_id','cast_sessions',['receiver_id'])


def downgrade():
    op.drop_table('cast_sessions')
