"""Personal, source-preserving album and video continuation."""
from alembic import op
import sqlalchemy as sa
revision = '0024_reading_progress'
down_revision = '0023_home_discovery_cache'
branch_labels = None
depends_on = None


def upgrade():
    op.execute('''CREATE TABLE catalog_reading_progress (
        item_id TEXT PRIMARY KEY REFERENCES catalog_items(id) ON DELETE CASCADE,
        kind TEXT NOT NULL,member_id TEXT REFERENCES catalog_items(id) ON DELETE SET NULL,
        position REAL NOT NULL DEFAULT 0,duration REAL NOT NULL DEFAULT 0,
        completed INTEGER NOT NULL DEFAULT 0,context_json TEXT NOT NULL DEFAULT '{}',
        observed_at INTEGER NOT NULL,updated_at TEXT NOT NULL)''')


def downgrade():
    if op.get_bind().execute(sa.text('SELECT count(*) FROM catalog_reading_progress')).scalar():
        raise RuntimeError('Reading progress exists; export it before downgrading.')
    op.execute('DROP TABLE catalog_reading_progress')
