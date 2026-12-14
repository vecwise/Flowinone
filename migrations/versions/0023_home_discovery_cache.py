"""Disposable, revision-scoped home aggregates shared with the worker."""
from alembic import op

revision = '0023_home_discovery_cache'
down_revision = '0022_collection_home_preferences'
branch_labels = None
depends_on = None


def upgrade():
    op.execute('''CREATE TABLE home_discovery_cache (
        cache_key TEXT PRIMARY KEY, namespace TEXT NOT NULL,
        payload BLOB NOT NULL,built_at TEXT NOT NULL)''')


def downgrade():
    op.execute('DROP TABLE home_discovery_cache')
