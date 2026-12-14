from alembic import command
from sqlalchemy import create_engine

from src.flowinone.catalog.browse import CatalogService
from src.flowinone.catalog.fts import CatalogSearchIndex
from src.flowinone.resource_library.database import ResourceDatabase, _alembic_config, sqlite_url


def test_rowid_migration_preserves_legacy_documents_and_publisher_tags(tmp_path):
    path = tmp_path / "catalog.sqlite3"
    command.upgrade(_alembic_config(path), "0026_album_publisher")
    legacy = create_engine(sqlite_url(path))
    with legacy.begin() as conn:
        conn.exec_driver_sql("""
            INSERT INTO catalog_items (id, identity_key, item_type, title, indexed_at)
            VALUES ('work', 'legacy:work', 'album', 'Work', 'now')
        """)
        conn.exec_driver_sql("""
            INSERT INTO catalog_field_values VALUES ('work', 'publisher', 'user', '["Publisher"]', 'now')
        """)
        conn.exec_driver_sql("""
            INSERT INTO catalog_fts (rowid, catalog_item_id, title, extracted_text)
            VALUES (17, 'work', 'Work', 'Original   excerpt'), (31, 'work', 'Work', 'Current   excerpt')
        """)
    legacy.dispose()

    database = ResourceDatabase(path)
    try:
        assert CatalogService(database).text_excerpts_for_items(["work", "absent"]) == {
            "work": "Current excerpt",
        }
        with database.write_transaction() as conn:
            index = CatalogSearchIndex(conn)
            previous = index.get("work")
            assert previous["rowid"] == 31
            assert previous["tags"] == "Publisher"
            index.replace("work", previous=previous, title="Updated", description=None,
                          tags=previous["tags"], extracted_text=previous["extracted_text"])
            assert conn.exec_driver_sql("""
                SELECT rowid FROM catalog_fts WHERE catalog_fts MATCH 'Updated'
            """).scalar_one() == 31
            assert conn.exec_driver_sql("""
                SELECT count(*) FROM catalog_fts_rowids WHERE catalog_item_id = 'work'
            """).scalar_one() == 2
            index.delete("work")

        assert CatalogService(database).text_excerpts_for_items(["work"]) == {}
        with database.engine.connect() as conn:
            assert conn.exec_driver_sql("SELECT count(*) FROM catalog_fts").scalar_one() == 0
            assert conn.exec_driver_sql("SELECT count(*) FROM catalog_fts_rowids").scalar_one() == 0
    finally:
        database.engine.dispose()
