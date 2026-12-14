"""Rebuild the two browse modes independently of Music folder membership."""

from alembic import op


revision = '0046_navigator_scope'
down_revision = '0045_bookmark_music_modes'
branch_labels = None
depends_on = None


def upgrade():
    from src.flowinone.catalog.modes import ModeService, mode_hostname

    conn = op.get_bind()
    native = conn.connection.driver_connection
    if not native.in_transaction:
        conn.exec_driver_sql('BEGIN IMMEDIATE')
    native.create_function('flowinone_mode_hostname', 1, mode_hostname, deterministic=True)
    conn.exec_driver_sql("""INSERT OR IGNORE INTO catalog_browse_mode_dirty
        SELECT id FROM catalog_items WHERE browse_mode='music'
        UNION SELECT catalog_item_id FROM catalog_origins WHERE source_kind IN ('bookmarks','eagle') AND stale=0""")
    ModeService.refresh(conn)
    conn.exec_driver_sql("""UPDATE runtime_state SET heartbeat_at=strftime('%Y-%m-%dT%H:%M:%fZ','now'),
        metadata_json=json_object('revision',lower(hex(randomblob(16)))) WHERE component='catalog_browse_cache'""")


def downgrade():
    # Let the previous release rebuild this derived field with its own rules.
    op.execute('INSERT OR IGNORE INTO catalog_browse_mode_dirty SELECT id FROM catalog_items')
