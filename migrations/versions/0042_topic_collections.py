"""Persist evidence-based Collections and personal exclusions."""
from alembic import op


revision = '0042_topic_collections'
down_revision = '0041_career_feedback'
branch_labels = None
depends_on = None


def upgrade():
    op.execute("""CREATE TABLE catalog_topic_collections (
        id TEXT PRIMARY KEY NOT NULL,
        label TEXT NOT NULL,
        description TEXT NOT NULL
    )""")
    op.execute("""CREATE TABLE catalog_topic_collection_items (
        collection_id TEXT NOT NULL REFERENCES catalog_topic_collections(id) ON DELETE CASCADE,
        catalog_item_id TEXT NOT NULL REFERENCES catalog_items(id) ON DELETE CASCADE,
        matched INTEGER NOT NULL CHECK(matched IN (0,1)),
        excluded INTEGER NOT NULL DEFAULT 0 CHECK(excluded IN (0,1)),
        PRIMARY KEY(collection_id, catalog_item_id)
    )""")
    op.execute("""CREATE INDEX idx_topic_collection_item
        ON catalog_topic_collection_items(catalog_item_id, collection_id) WHERE matched=1 AND excluded=0""")


def downgrade():
    if op.get_bind().exec_driver_sql(
        'SELECT 1 FROM catalog_topic_collection_items WHERE excluded=1 LIMIT 1'
    ).first():
        raise RuntimeError('Restore personal topic exclusions before downgrading.')
    op.execute("DELETE FROM runtime_state WHERE component='topic_collections_v1'")
    op.execute('DROP TABLE catalog_topic_collection_items')
    op.execute('DROP TABLE catalog_topic_collections')
