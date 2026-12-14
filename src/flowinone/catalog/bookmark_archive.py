"""Archive only Chrome origins, never the canonical content or upstream file.

All Chrome bookmarks of the same canonical item share this source-level state.
The key survives sync, folder moves and accepted GUID-bound URL changes.
"""
from sqlalchemy import text

from src.flowinone.resource_library.models import new_id, utc_now_text


def origin_archive_sql(alias: str, archive: str = "active") -> str:
    archived = ("EXISTS (SELECT 1 FROM catalog_bookmark_archives ba "
                f"WHERE ba.catalog_item_id={alias}.catalog_item_id)")
    if archive == "archived":
        return f"({alias}.source_kind='bookmarks' AND {archived})"
    return f"({alias}.source_kind!='bookmarks' OR NOT {archived})"


class BookmarkArchiveService:
    def __init__(self, database):
        self.database = database

    def archived_ids(self, item_ids):
        ids = list(dict.fromkeys(item_ids))
        if not ids:
            return set()
        params = {f"id_{index}": value for index, value in enumerate(ids)}
        with self.database.engine.connect() as conn:
            return set(conn.execute(text(
                "SELECT ba.catalog_item_id FROM catalog_bookmark_archives ba WHERE ba.catalog_item_id IN ("
                + ",".join(f":{key}" for key in params) + ") AND EXISTS (SELECT 1 FROM catalog_origins o WHERE o.catalog_item_id=ba.catalog_item_id AND o.source_kind='bookmarks' AND o.stale=0)"
            ), params).scalars())

    def archived_urls(self):
        from src.flowinone.resource_library.canonical import normalize_resource_url
        with self.database.engine.connect() as conn:
            urls = conn.execute(text("""SELECT DISTINCT o.original_url FROM catalog_origins o
                JOIN catalog_bookmark_archives ba ON ba.catalog_item_id=o.catalog_item_id
                WHERE o.source_kind='bookmarks' AND o.stale=0 AND o.original_url IS NOT NULL""")).scalars()
            return {normalize_resource_url(url) for url in urls}

    def set_archived(self, item_id: str, archived: bool):
        with self.database.write_transaction() as conn:
            if not conn.execute(text("""SELECT 1 FROM catalog_origins o
                JOIN catalog_items i ON i.id=o.catalog_item_id
                WHERE i.id=:id AND i.is_deleted=0 AND o.source_kind='bookmarks' AND o.stale=0 LIMIT 1
            """), {"id": item_id}).scalar():
                raise LookupError("找不到目前的 Chrome 書籤來源。")
            if archived:
                conn.execute(text("""INSERT INTO catalog_bookmark_archives(catalog_item_id,archived_at)
                    VALUES(:id,:now) ON CONFLICT(catalog_item_id) DO NOTHING"""),
                    {"id": item_id, "now": utc_now_text()})
            else:
                conn.execute(text("DELETE FROM catalog_bookmark_archives WHERE catalog_item_id=:id"), {"id": item_id})
            conn.execute(text("""INSERT INTO catalog_events(id,catalog_item_id,event_type,metadata_json,created_at)
                VALUES(:event,:id,:kind,'{}',:now)"""),
                {"event": new_id(), "id": item_id, "kind": "archive_bookmark" if archived else "restore_bookmark", "now": utc_now_text()})
        from .browse import CatalogService
        CatalogService.mark_browse_data_changed(self.database)
        return {"id": item_id, "bookmark_archived": archived}
