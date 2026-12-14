"""Backfill and maintain an indexed browse mode for each Catalog item."""

from alembic import op

revision = "0030_stored_browse_modes"
down_revision = "0029_local_origin_paths"
branch_labels = None
depends_on = None

# Changes to an album's explicit mode or deletion status also affect its members.
_MEMBERS = "SELECT member_id FROM catalog_album_members WHERE album_id={row}.id"
_EAGLE = "SELECT catalog_item_id FROM catalog_origins WHERE source_kind='eagle' AND stale=0"
_TRACKED = {
    "catalog_items": (
        ("SELECT {row}.id", _MEMBERS),
        "item_type,is_deleted",
        "OLD.item_type IS NOT NEW.item_type OR OLD.is_deleted IS NOT NEW.is_deleted",
    ),
    "catalog_origins": (
        ("SELECT {row}.catalog_item_id",),
        "catalog_item_id,source_kind,stale,metadata_json,source_path,original_url",
        " OR ".join(
            f"OLD.{column} IS NOT NEW.{column}"
            for column in ("catalog_item_id", "source_kind", "stale", "metadata_json", "source_path", "original_url")
        ),
    ),
    "catalog_item_tags": (
        ("SELECT {row}.catalog_item_id",),
        "catalog_item_id,tag_id",
        "OLD.catalog_item_id IS NOT NEW.catalog_item_id OR OLD.tag_id IS NOT NEW.tag_id",
    ),
    "catalog_field_values": (
        (
            "SELECT {row}.catalog_item_id WHERE {row}.field_key IN ('browse_mode','censorship')",
            "SELECT member_id FROM catalog_album_members WHERE album_id={row}.catalog_item_id "
            "AND {row}.field_key='browse_mode'",
        ),
        "catalog_item_id,field_key,source,values_json",
        " OR ".join(
            f"OLD.{column} IS NOT NEW.{column}"
            for column in ("catalog_item_id", "field_key", "source", "values_json")
        ),
    ),
    "catalog_album_members": (
        ("SELECT {row}.member_id",),
        "album_id,member_id",
        "OLD.album_id IS NOT NEW.album_id OR OLD.member_id IS NOT NEW.member_id",
    ),
    "runtime_state": (
        (
            "SELECT id FROM catalog_items WHERE {row}.component='browse_mode_rules'",
            _EAGLE + " AND {row}.component IN ('eagle_mode_folders','browse_mode_libraries')",
        ),
        "component,metadata_json",
        "OLD.component IS NOT NEW.component OR OLD.metadata_json IS NOT NEW.metadata_json",
    ),
    "catalog_sync_state": (
        (_EAGLE + " AND {row}.source_kind='eagle'",),
        "source_kind,source_signature",
        "OLD.source_kind IS NOT NEW.source_kind OR OLD.source_signature IS NOT NEW.source_signature",
    ),
}
_OPERATIONS = {"insert": ("NEW",), "update": ("OLD", "NEW"), "delete": ("OLD",)}


def upgrade():
    from src.flowinone.catalog.modes import ModeService, mode_hostname

    conn = op.get_bind()
    native = conn.connection.driver_connection
    if not native.in_transaction:
        conn.exec_driver_sql("BEGIN IMMEDIATE")
    native.create_function("flowinone_mode_hostname", 1, mode_hostname, deterministic=True)
    op.execute("""ALTER TABLE catalog_items ADD COLUMN browse_mode TEXT NOT NULL DEFAULT 'non-h'
        CHECK (browse_mode IN ('h','non-h','music'))""")
    op.execute("CREATE TABLE catalog_browse_mode_dirty (item_id TEXT PRIMARY KEY) WITHOUT ROWID")
    ModeService.refresh(conn, backfill=True)
    op.execute("CREATE INDEX idx_catalog_items_browse_mode ON catalog_items(browse_mode,is_deleted)")
    for table, (queries, columns, changed) in _TRACKED.items():
        for operation, rows in _OPERATIONS.items():
            event = f"UPDATE OF {columns}" if operation == "update" else operation.upper()
            condition = f"WHEN {changed}" if operation == "update" else ""
            body = "\n".join(
                "INSERT INTO catalog_browse_mode_dirty " + query.format(row=row)
                + " ON CONFLICT(item_id) DO NOTHING;"
                for row in rows for query in queries
            )
            op.execute(f"""CREATE TRIGGER mode_dirty_{table}_{operation}
                AFTER {event} ON {table} {condition} BEGIN {body} END""")
    op.execute("""CREATE TRIGGER mode_dirty_catalog_tags_update
        AFTER UPDATE OF normalized_name ON catalog_tags
        WHEN OLD.normalized_name IS NOT NEW.normalized_name BEGIN
        INSERT INTO catalog_browse_mode_dirty
        SELECT catalog_item_id FROM catalog_item_tags WHERE tag_id=NEW.id
        ON CONFLICT(item_id) DO NOTHING;
        END""")
    op.execute("""UPDATE runtime_state SET heartbeat_at=strftime('%Y-%m-%dT%H:%M:%fZ','now'),
        metadata_json=json_object('revision',lower(hex(randomblob(16)))) WHERE component='catalog_browse_cache'""")


def downgrade():
    op.execute("DROP TRIGGER mode_dirty_catalog_tags_update")
    for table in _TRACKED:
        for operation in _OPERATIONS:
            op.execute(f"DROP TRIGGER mode_dirty_{table}_{operation}")
    op.execute("DROP INDEX idx_catalog_items_browse_mode")
    op.execute("DROP TABLE catalog_browse_mode_dirty")
    op.execute("ALTER TABLE catalog_items DROP COLUMN browse_mode")
