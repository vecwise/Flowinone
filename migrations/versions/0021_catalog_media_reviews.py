"""Pending media decisions and item-owned manual browse categories."""
from alembic import op

revision = '0021_catalog_media_reviews'
down_revision = '0020_catalog_preferences'
branch_labels = None
depends_on = None


def upgrade():
    op.execute('''CREATE TABLE catalog_media_reviews (
        catalog_item_id TEXT PRIMARY KEY REFERENCES catalog_items(id) ON DELETE CASCADE,
        review_key TEXT NOT NULL, original_url TEXT NOT NULL, reason TEXT NOT NULL,
        decision TEXT CHECK(decision IN ('video','album','page')),
        revision TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)''')


def downgrade():
    op.execute('DROP TABLE catalog_media_reviews')
