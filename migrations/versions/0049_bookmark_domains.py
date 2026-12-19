"""Reclassify existing bookmarks using both folders and NSFW domains."""
from alembic import op

revision = '0049_bookmark_domains'
down_revision = '0048_local_nsfw'
branch_labels = None
depends_on = None


def _queue_bookmarks():
    op.execute("""INSERT OR IGNORE INTO catalog_browse_mode_dirty
        SELECT catalog_item_id FROM catalog_origins WHERE source_kind='bookmarks' AND stale=0""")


def upgrade():
    from src.flowinone.catalog.modes import ModeService, mode_hostname

    conn = op.get_bind()
    native = conn.connection.driver_connection
    native.create_function('flowinone_mode_hostname', 1, mode_hostname, deterministic=True)
    _queue_bookmarks()
    if ModeService.refresh(conn):
        conn.exec_driver_sql("""UPDATE runtime_state SET heartbeat_at=strftime('%Y-%m-%dT%H:%M:%fZ','now'),
            metadata_json=json_object('revision',lower(hex(randomblob(16)))) WHERE component='catalog_browse_cache'""")


def downgrade():
    # The previous release will reapply its own folder-only policy.
    _queue_bookmarks()
