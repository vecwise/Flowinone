"""Persist user-owned smart Collection rules, never copied memberships."""
from alembic import op
import sqlalchemy as sa

revision = '0018_smart_collections'
down_revision = '0017_browse_modes'
branch_labels = None
depends_on = None


def upgrade():
    op.execute('''CREATE TABLE smart_collections (
        id TEXT PRIMARY KEY, label TEXT NOT NULL, description TEXT NOT NULL DEFAULT '',
        mode TEXT NOT NULL CHECK(mode IN ('non-h','h','music')),
        rules_json TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)''')
    op.execute('CREATE UNIQUE INDEX idx_smart_collection_label ON smart_collections(mode,label COLLATE NOCASE)')


def downgrade():
    if op.get_bind().execute(sa.text('SELECT COUNT(*) FROM smart_collections')).scalar():
        raise RuntimeError('Export or remove custom Collections before downgrading; their rules would be lost.')
    op.execute('DROP TABLE smart_collections')
