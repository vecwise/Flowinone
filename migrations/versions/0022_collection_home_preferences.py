"""User-owned Collection home choices and stable candidate rule references."""
from alembic import op
import sqlalchemy as sa

revision = '0022_collection_home_preferences'
down_revision = '0021_catalog_media_reviews'
branch_labels = None
depends_on = None


def upgrade():
    op.execute('''CREATE TABLE collection_home_preferences (
        entry_key TEXT PRIMARY KEY,mode TEXT NOT NULL,label TEXT NOT NULL,description TEXT NOT NULL DEFAULT '',
        rules_json TEXT NOT NULL DEFAULT '',candidate_kind TEXT NOT NULL DEFAULT 'saved',
        pinned INTEGER NOT NULL DEFAULT 0,hidden INTEGER NOT NULL DEFAULT 0,sort_order INTEGER NOT NULL DEFAULT 0,
        cover_item_id TEXT REFERENCES catalog_items(id) ON DELETE SET NULL,
        saved_collection_key TEXT REFERENCES smart_collections(id) ON DELETE SET NULL,
        last_visited_at TEXT,visit_count INTEGER NOT NULL DEFAULT 0,updated_at TEXT NOT NULL)''')
    op.execute('CREATE INDEX idx_collection_home_mode ON collection_home_preferences(mode,hidden,pinned,sort_order)')


def downgrade():
    if op.get_bind().execute(sa.text('SELECT COUNT(*) FROM collection_home_preferences')).scalar():
        raise RuntimeError('Collection home choices exist; export them before downgrading.')
    op.execute('DROP TABLE collection_home_preferences')
