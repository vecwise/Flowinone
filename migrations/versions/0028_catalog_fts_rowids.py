"""Index the mapping from Catalog item IDs to FTS document rowids."""

from alembic import op

revision = "0028_catalog_fts_rowids"
down_revision = "0027_publisher_tags"
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""
        CREATE TABLE IF NOT EXISTS catalog_fts_rowids (
            fts_rowid INTEGER PRIMARY KEY,
            catalog_item_id TEXT NOT NULL
        )
    """)
    op.execute("""
        INSERT OR REPLACE INTO catalog_fts_rowids (fts_rowid, catalog_item_id)
        SELECT rowid, catalog_item_id FROM catalog_fts WHERE catalog_item_id IS NOT NULL
    """)
    op.execute("""
        CREATE INDEX IF NOT EXISTS idx_catalog_fts_rowids_item
        ON catalog_fts_rowids (catalog_item_id)
    """)


def downgrade():
    op.execute("DROP TABLE catalog_fts_rowids")
