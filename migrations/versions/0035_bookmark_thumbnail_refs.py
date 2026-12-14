"""Index references used to reclaim retired Chrome bookmark thumbnails."""

from alembic import op


revision = "0035_bookmark_thumbnail_refs"
down_revision = "0034_resource_change_revision"
branch_labels = None
depends_on = None

_ORIGIN_REF = "CASE WHEN json_valid(metadata_json) THEN json_extract(metadata_json, '$.thumbnail_ref') END"
_BOOKMARK_ROUTE = "'/api/bookmark-thumbnails/*/image'"


def upgrade():
    conn = op.get_bind()
    if not conn.connection.driver_connection.in_transaction:
        conn.exec_driver_sql("BEGIN IMMEDIATE")
    op.execute(f"""
        CREATE INDEX idx_catalog_bookmark_thumbnail_ref ON catalog_items(thumbnail_ref)
        WHERE thumbnail_ref GLOB {_BOOKMARK_ROUTE}
    """)
    op.execute(f"""
        CREATE INDEX idx_origin_bookmark_thumbnail_ref ON catalog_origins(({_ORIGIN_REF}))
        WHERE stale=0 AND ({_ORIGIN_REF}) GLOB {_BOOKMARK_ROUTE}
    """)


def downgrade():
    op.drop_index("idx_origin_bookmark_thumbnail_ref", table_name="catalog_origins")
    op.drop_index("idx_catalog_bookmark_thumbnail_ref", table_name="catalog_items")
