"""Explicit taste feedback, independently owned by each browsing mode."""
from alembic import op

revision = '0020_catalog_preferences'
down_revision = '0019_catalog_web_metrics'
branch_labels = None
depends_on = None


def upgrade():
    op.execute('''CREATE TABLE catalog_preference_feedback (
        mode TEXT NOT NULL CHECK(mode IN ('music','h','non-h')),
        catalog_item_id TEXT NOT NULL REFERENCES catalog_items(id) ON DELETE CASCADE,
        value INTEGER NOT NULL CHECK(value IN (-1,1)),
        features_json TEXT NOT NULL, updated_at TEXT NOT NULL,
        PRIMARY KEY(mode,catalog_item_id))''')


def downgrade():
    op.execute('DROP TABLE catalog_preference_feedback')
