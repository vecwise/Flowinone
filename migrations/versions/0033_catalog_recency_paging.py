"""Index Catalog recency pages and the albums used to collapse member cards."""

from alembic import op


revision = "0033_catalog_recency_paging"
down_revision = "0032_stored_media_category"
branch_labels = None
depends_on = None


def upgrade():
    conn = op.get_bind()
    if not conn.connection.driver_connection.in_transaction:
        conn.exec_driver_sql("BEGIN IMMEDIATE")
    op.execute("""CREATE INDEX idx_catalog_items_browse_recency
        ON catalog_items(browse_mode, COALESCE(captured_at,indexed_at) DESC, id)
        WHERE is_deleted=0""")
    op.execute("""CREATE INDEX idx_catalog_items_browse_albums
        ON catalog_items(browse_mode, id)
        WHERE is_deleted=0 AND item_type='album'""")


def downgrade():
    op.drop_index("idx_catalog_items_browse_albums", table_name="catalog_items")
    op.drop_index("idx_catalog_items_browse_recency", table_name="catalog_items")
