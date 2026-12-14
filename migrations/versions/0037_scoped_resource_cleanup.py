"""Index resource identity, managed paths, and Catalog deletion references."""

from alembic import op

revision = "0037_scoped_resource_cleanup"
down_revision = "0036_bookmark_resource_rowids"
branch_labels = None
depends_on = None

_REFERENCES = (
    ("idx_browse_sessions_focused_item", "browse_sessions", "focused_item_id"),
    ("idx_catalog_duplicate_reviews_canonical_item", "catalog_duplicate_reviews", "canonical_item_id"),
    ("idx_catalog_preference_feedback_item", "catalog_preference_feedback", "catalog_item_id"),
    ("idx_collection_home_preferences_cover_item", "collection_home_preferences", "cover_item_id"),
    ("idx_catalog_reading_progress_member", "catalog_reading_progress", "member_id"),
    ("idx_resources_thumbnail_path", "resources", "thumbnail_path"),
    ("idx_resources_favicon_path", "resources", "favicon_path"),
    ("idx_resources_screenshot_path", "resources", "screenshot_path"),
)


def upgrade():
    conn = op.get_bind()
    if not conn.connection.driver_connection.in_transaction:
        conn.exec_driver_sql("BEGIN IMMEDIATE")
    # The Resource table rebuild in 0008 removed its original URL hash index.
    op.create_index("idx_resources_url_hash", "resources", ["url_hash"])
    for name, table, column in _REFERENCES:
        op.execute(f"CREATE INDEX {name} ON {table}({column}) WHERE {column} IS NOT NULL")


def downgrade():
    for name, table, _ in reversed(_REFERENCES):
        op.drop_index(name, table_name=table)
    op.drop_index("idx_resources_url_hash", table_name="resources")
