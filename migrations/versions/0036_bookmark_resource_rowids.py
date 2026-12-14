"""Index compact Chrome snapshots and map Resource documents to FTS rowids."""

from alembic import op

from src.flowinone.bookmarks.node_fingerprint import SNAPSHOT_FIELDS, snapshot_fingerprint


revision = "0036_bookmark_resource_rowids"
down_revision = "0035_bookmark_thumbnail_refs"
branch_labels = None
depends_on = None


def upgrade():
    conn = op.get_bind()
    if not conn.connection.driver_connection.in_transaction:
        conn.exec_driver_sql("BEGIN IMMEDIATE")
    op.execute("""
        CREATE TABLE resource_fts_rowids (
            fts_rowid INTEGER PRIMARY KEY,
            resource_id TEXT NOT NULL
        )
    """)
    op.execute("""
        INSERT INTO resource_fts_rowids (fts_rowid, resource_id)
        SELECT rowid, resource_id FROM resource_fts WHERE resource_id IS NOT NULL
    """)
    op.execute("CREATE INDEX idx_resource_fts_rowids_resource ON resource_fts_rowids(resource_id)")
    op.execute("ALTER TABLE chrome_bookmark_nodes ADD COLUMN snapshot_fingerprint BLOB")
    columns = ", ".join(SNAPSHOT_FIELDS)
    nodes = conn.exec_driver_sql(f"SELECT rowid, {columns} FROM chrome_bookmark_nodes").all()
    if nodes:
        conn.exec_driver_sql(
            "UPDATE chrome_bookmark_nodes SET snapshot_fingerprint=? WHERE rowid=?",
            [(snapshot_fingerprint(values), rowid) for rowid, *values in nodes],
        )
    op.execute("""
        CREATE INDEX idx_chrome_node_snapshot
        ON chrome_bookmark_nodes(source_id,guid,snapshot_fingerprint,catalog_item_id,resource_id,unsupported_reason)
    """)
    op.execute("CREATE INDEX idx_bookmark_binding_status ON bookmark_bindings(source_id,guid,status)")


def downgrade():
    op.drop_index("idx_bookmark_binding_status", table_name="bookmark_bindings")
    op.drop_index("idx_chrome_node_snapshot", table_name="chrome_bookmark_nodes")
    op.execute("ALTER TABLE chrome_bookmark_nodes DROP COLUMN snapshot_fingerprint")
    op.drop_table("resource_fts_rowids")
