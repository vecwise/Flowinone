"""Resource FTS writes addressed by an indexed resource-to-rowid mapping."""

from sqlalchemy import text


class ResourceSearchIndex:
    def __init__(self, connection):
        self.connection = connection

    def insert(self, resource_id, *, title, summary_one_line=None, summary_short=None,
               why_this_matters=None, extracted_text=None):
        document = self.connection.execute(text("""
            INSERT INTO resource_fts (
                resource_id, title, summary_one_line, summary_short, why_this_matters, extracted_text
            ) VALUES (
                :id, :title, :summary_one_line, :summary_short, :why_this_matters, :extracted_text
            )
        """), {"id": resource_id, "title": title, "summary_one_line": summary_one_line,
               "summary_short": summary_short, "why_this_matters": why_this_matters,
               "extracted_text": extracted_text})
        self.connection.execute(text("""
            INSERT OR REPLACE INTO resource_fts_rowids (fts_rowid, resource_id)
            VALUES (:rowid, :id)
        """), {"rowid": document.lastrowid, "id": resource_id})

    def update_title(self, resource_id, title):
        self.connection.execute(text("""
            UPDATE resource_fts SET title=:title
            WHERE rowid = (
                SELECT fts_rowid FROM resource_fts_rowids
                WHERE resource_id=:id ORDER BY fts_rowid DESC LIMIT 1
            ) AND resource_id=:id AND title IS NOT :title
        """), {"id": resource_id, "title": title})

    def delete(self, resource_id):
        params = {"id": resource_id}
        self.connection.execute(text("""
            DELETE FROM resource_fts
            WHERE rowid IN (SELECT fts_rowid FROM resource_fts_rowids WHERE resource_id=:id)
                AND resource_id=:id
        """), params)
        self.connection.execute(text("DELETE FROM resource_fts_rowids WHERE resource_id=:id"), params)
