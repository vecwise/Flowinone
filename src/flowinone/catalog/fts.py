"""Catalog FTS document lookups by an indexed item-to-rowid mapping."""

from sqlalchemy import bindparam, text

# Keep the indexed mapping as the outer loop so FTS receives a rowid constraint.
_DOCUMENT_JOIN = """
    FROM catalog_fts_rowids ref
    CROSS JOIN catalog_fts doc ON doc.rowid = ref.fts_rowid
        AND doc.catalog_item_id = ref.catalog_item_id
"""


class CatalogSearchIndex:
    """Read and modify FTS documents on the caller's connection."""

    def __init__(self, connection):
        self.connection = connection

    def get(self, item_id):
        return self.connection.execute(text(f"""
            SELECT doc.rowid, doc.* {_DOCUMENT_JOIN}
            WHERE ref.catalog_item_id = :item ORDER BY ref.fts_rowid DESC LIMIT 1
        """), {"item": item_id}).mappings().first()

    def documents(self, item_id):
        return self.connection.execute(text(f"""
            SELECT doc.* {_DOCUMENT_JOIN} WHERE ref.catalog_item_id = :item
        """), {"item": item_id}).mappings()

    def excerpts(self, item_ids, *, length):
        statement = text(f"""
            SELECT ref.catalog_item_id, substr(doc.extracted_text, 1, :length) AS excerpt
            {_DOCUMENT_JOIN}
            WHERE ref.catalog_item_id IN :items
            ORDER BY ref.fts_rowid
        """).bindparams(bindparam("items", expanding=True))
        rows = self.connection.execute(statement, {"items": item_ids, "length": length})
        return {item_id: " ".join((excerpt or "").split()) for item_id, excerpt in rows}

    def replace(self, item_id, *, previous, title, description, tags, extracted_text):
        values = dict(catalog_item_id=item_id, title=title or "", description=description or "",
                      tags=tags or "", extracted_text=extracted_text or "")
        if previous and all((previous[key] or "") == value for key, value in values.items()):
            return
        if previous:
            values["rowid"] = previous["rowid"]
            self.connection.execute(text(
                "UPDATE catalog_fts SET title=:title,description=:description,tags=:tags,"
                "extracted_text=:extracted_text WHERE rowid=:rowid"
            ), values)
        else:
            result = self.connection.execute(text(
                "INSERT INTO catalog_fts(catalog_item_id,title,description,tags,extracted_text) "
                "VALUES(:catalog_item_id,:title,:description,:tags,:extracted_text)"
            ), values)
            self.connection.execute(text("""
                INSERT OR REPLACE INTO catalog_fts_rowids (fts_rowid, catalog_item_id)
                VALUES (:rowid, :item)
            """), {"rowid": result.lastrowid, "item": item_id})

    def delete(self, item_id):
        params = {"item": item_id}
        self.connection.execute(text("""
            DELETE FROM catalog_fts
            WHERE rowid IN (SELECT fts_rowid FROM catalog_fts_rowids WHERE catalog_item_id = :item)
                AND catalog_item_id = :item
        """), params)
        self.connection.execute(text("""
            DELETE FROM catalog_fts_rowids WHERE catalog_item_id = :item
        """), params)
