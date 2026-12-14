"""Backfill and index the effective Catalog media category."""

from alembic import op


revision = "0032_stored_media_category"
down_revision = "0031_confirmed_series"
branch_labels = None
depends_on = None

_TRIGGERS = {
    "media_dirty_item_insert": (
        "AFTER INSERT ON catalog_items",
        "SELECT NEW.id",
    ),
    "media_dirty_item_update": (
        "AFTER UPDATE OF item_type,original_url ON catalog_items "
        "WHEN OLD.item_type IS NOT NEW.item_type OR OLD.original_url IS NOT NEW.original_url",
        "SELECT NEW.id",
    ),
    "media_dirty_review_insert": (
        "AFTER INSERT ON catalog_media_reviews WHEN NEW.decision IS NOT NULL",
        "SELECT NEW.catalog_item_id",
    ),
    "media_dirty_review_delete": (
        "AFTER DELETE ON catalog_media_reviews WHEN OLD.decision IS NOT NULL",
        "SELECT OLD.catalog_item_id",
    ),
    "media_dirty_review_update": (
        "AFTER UPDATE OF catalog_item_id,original_url,decision ON catalog_media_reviews "
        "WHEN (OLD.decision IS NOT NULL OR NEW.decision IS NOT NULL) AND ("
        "OLD.catalog_item_id IS NOT NEW.catalog_item_id OR OLD.original_url IS NOT NEW.original_url "
        "OR OLD.decision IS NOT NEW.decision)",
        "SELECT OLD.catalog_item_id UNION SELECT NEW.catalog_item_id",
    ),
}


def _invalidate():
    op.execute("""UPDATE runtime_state SET heartbeat_at=strftime('%Y-%m-%dT%H:%M:%fZ','now'),
        metadata_json=json_object('revision',lower(hex(randomblob(16))))
        WHERE component='catalog_browse_cache'""")


def upgrade():
    from src.flowinone.catalog.media import refresh_media_categories

    conn = op.get_bind()
    if not conn.connection.driver_connection.in_transaction:
        conn.exec_driver_sql("BEGIN IMMEDIATE")
    op.execute("""ALTER TABLE catalog_items ADD COLUMN media_category TEXT NOT NULL DEFAULT 'page'
        CHECK (media_category IN ('video','image','album','page'))""")
    op.execute("CREATE TABLE catalog_media_dirty (item_id TEXT PRIMARY KEY) WITHOUT ROWID")
    refresh_media_categories(conn)
    op.execute("""CREATE INDEX idx_catalog_items_media_category
        ON catalog_items(media_category,browse_mode,is_deleted)""")
    for name, (event, items) in _TRIGGERS.items():
        op.execute(f"""CREATE TRIGGER {name} {event} BEGIN
            INSERT INTO catalog_media_dirty
            SELECT * FROM ({items}) WHERE 1 ON CONFLICT(item_id) DO NOTHING;
        END""")
    _invalidate()


def downgrade():
    for name in _TRIGGERS:
        op.execute(f"DROP TRIGGER {name}")
    op.execute("DROP INDEX idx_catalog_items_media_category")
    op.execute("DROP TABLE catalog_media_dirty")
    op.execute("ALTER TABLE catalog_items DROP COLUMN media_category")
    op.execute("DELETE FROM runtime_state WHERE component='catalog_media_policy'")
    _invalidate()
