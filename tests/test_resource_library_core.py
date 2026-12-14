import pytest
from sqlalchemy import inspect

from src.flowinone.catalog.browse import CatalogService
from src.flowinone.catalog.query import CatalogQuery
from src.flowinone.resource_library.canonical import (
    InvalidResourceURL,
    normalize_resource_url,
)
from src.flowinone.resource_library.database import ResourceDatabase
from src.flowinone.resource_library.importers import (
    BookmarkRecord,
    iter_chrome_json_bookmarks,
    iter_netscape_bookmark_html,
)
from src.flowinone.resource_library.jobs import JobQueue
from src.flowinone.resource_library.service import ResourceService


@pytest.fixture
def resource_service(tmp_path):
    database = ResourceDatabase(tmp_path / "resource.db")
    try:
        yield ResourceService(database, link_thumbnail_cache=False)
    finally:
        database.dispose()


def test_migration_creates_domain_and_fts_tables(tmp_path):
    database = ResourceDatabase(tmp_path / "resource.db")
    try:
        tables = set(inspect(database.engine).get_table_names())
        assert {
            "resources",
            "resource_origins",
            "resource_tags",
            "processing_jobs",
            "resource_fts",
            "alembic_version",
        } <= tables
        assert {
            "collections",
            "draft_notes",
            "entries",
            "projects",
            "output_assets",
        }.isdisjoint(tables)
    finally:
        database.dispose()

    reopened = ResourceDatabase(tmp_path / "resource.db")
    try:
        assert "resources" in inspect(reopened.engine).get_table_names()
    finally:
        reopened.dispose()


def test_resource_fts_rowid_migration_backfills_all_existing_documents(tmp_path):
    from alembic import command
    from sqlalchemy import create_engine

    from src.flowinone.resource_library.database import _alembic_config, sqlite_url
    from src.flowinone.resource_library.fts import ResourceSearchIndex

    path = tmp_path / "resource.db"
    command.upgrade(_alembic_config(path), "0035_bookmark_thumbnail_refs")
    engine = create_engine(sqlite_url(path))
    with engine.begin() as conn:
        conn.exec_driver_sql("""
            INSERT INTO resource_fts(rowid,resource_id,title,extracted_text) VALUES
                (2,'target','First','Body 1'), (5,'target','Second','Body 2'),
                (9,'neighbor','Independent','Body 3')
        """)
    engine.dispose()
    database = ResourceDatabase(path)
    with database.write_transaction() as conn:
        index = ResourceSearchIndex(conn)
        index.update_title("target", "Renamed")
        assert conn.exec_driver_sql("""
            SELECT rowid,title,extracted_text FROM resource_fts ORDER BY rowid
        """).all() == [(2, "First", "Body 1"), (5, "Renamed", "Body 2"), (9, "Independent", "Body 3")]
        index.delete("target")
        assert conn.exec_driver_sql("SELECT rowid FROM resource_fts").scalars().all() == [9]
        assert conn.exec_driver_sql("SELECT fts_rowid FROM resource_fts_rowids").scalars().all() == [9]
    database.dispose()


def test_resource_url_identity_and_scheme_validation():
    assert normalize_resource_url("HTTPS://Example.COM/a/?utm_source=x#frag") == "https://example.com/a"
    with pytest.raises(InvalidResourceURL):
        normalize_resource_url("file:///etc/passwd")


def test_chrome_json_preserves_multiple_folder_placements():
    payload = {
        "roots": {
            "bookmark_bar": {
                "type": "folder",
                "name": "Bookmarks",
                "children": [
                    {
                        "type": "folder",
                        "name": "A",
                        "children": [
                            {"type": "url", "id": "1", "name": "One", "url": "https://example.com"}
                        ],
                    },
                    {
                        "type": "folder",
                        "name": "B",
                        "children": [
                            {"type": "url", "id": "2", "name": "Two", "url": "https://example.com"}
                        ],
                    },
                ],
            }
        }
    }
    records = list(iter_chrome_json_bookmarks(payload))
    assert [record.folder_path for record in records] == ["Bookmarks / A", "Bookmarks / B"]


def test_netscape_html_importer_keeps_nested_folder():
    html = """
    <!DOCTYPE NETSCAPE-Bookmark-file-1>
    <DL><p>
      <DT><H3>Research</H3>
      <DL><p>
        <DT><A HREF="https://example.com/a" ADD_DATE="1700000000">Example</A>
      </DL><p>
    </DL><p>
    """
    records = list(iter_netscape_bookmark_html(html))
    assert len(records) == 1
    assert records[0].folder_path == "Research"
    assert records[0].source == "chrome_html"


def test_duplicate_urls_merge_but_origins_and_fts_remain(resource_service):
    summary = resource_service.import_records(
        [
            BookmarkRecord("https://example.com/a?utm_source=one", "Knowledge Base", "A"),
            BookmarkRecord("https://example.com/a", "Duplicate", "B"),
        ],
        enqueue=False,
        link_thumbnails=False,
    )
    assert summary.created == 1
    assert summary.duplicates == 1
    assert resource_service.repository.stats()["total"] == 1
    page = resource_service.repository.list(query="Knowledge")
    assert page.total == 1
    detail = resource_service.repository.get(page.items[0]["id"])
    assert {origin["folder_path"] for origin in detail["origins"]} == {"A", "B"}


def test_renderer_metadata_tags_and_job_retry(resource_service):
    result = resource_service.create_url(
        "https://example.com/resource",
        title="Resource",
        enqueue=False,
    )
    resource_id = result["resource"]["id"]
    updated = resource_service.update_resource(resource_id, {"title": "Updated Resource"})
    assert updated["title"] == "Updated Resource"
    tagged = resource_service.replace_tags(resource_id, ["AI", "Knowledge Base"])
    assert {name.casefold() for name in tagged["tag_names"]} >= {"ai", "knowledge base"}

    queue = JobQueue(resource_service.database)
    job = queue.queue("fetch_metadata", resource_id=resource_id, payload={"url": "https://example.com"})
    claimed = queue.claim("test-owner")
    assert [row["id"] for row in claimed] == [job["id"]]
    assert queue.fail(job["id"], "temporary", owner=claimed[0]["lease_owner"]) == "retry"


def test_resource_edits_refresh_catalog_after_commit(resource_service):
    resource = resource_service.create_url(
        "https://example.com/projected", title="Original", enqueue=False
    )["resource"]
    catalog = CatalogService(resource_service.database)
    query = CatalogQuery.create(sources=["resources"])
    assert catalog.list(query)["items"][0]["title"] == "Original"

    resource_service.update_resource(resource["id"], {"title": "Updated"})
    resource_service.replace_tags(resource["id"], ["Architecture"])
    item = catalog.list(query)["items"][0]
    assert item["title"] == "Updated"
    assert "Architecture" in item["tags"]


def test_file_import_refreshes_resource_catalog(resource_service, tmp_path):
    bookmarks = tmp_path / "bookmarks.html"
    bookmarks.write_text(
        '<!DOCTYPE NETSCAPE-Bookmark-file-1><DL><p>'
        '<DT><A HREF="https://calendar.google.com/calendar/">Imported</A></DL><p>',
        encoding="utf-8",
    )
    assert resource_service.import_file(bookmarks, format_hint="html", enqueue=False).created == 1
    query = CatalogQuery.create(sources=["resources"])
    catalog = CatalogService(resource_service.database)
    item = catalog.list(query)["items"][0]
    assert item["title"] == "Imported"
    assert '行事曆' in item['tags']
    assert [item['id'] for item in catalog.list(CatalogQuery.create(q='行事曆'))['items']] == [item['id']]


def test_reimport_replaces_generated_tags_without_changing_recommendations(resource_service, tmp_path):
    from src.flowinone.catalog.classification import ClassificationService
    from src.flowinone.catalog.discovery import DiscoveryService

    bookmarks = tmp_path / 'bookmarks.html'

    def import_titles(*titles):
        bookmarks.write_text('<!DOCTYPE NETSCAPE-Bookmark-file-1><DL>' + ''.join(
            f'<DT><A HREF="https://example.com/{index}">{title}</A>' for index, title in enumerate(titles)) + '</DL>')
        return resource_service.import_file(bookmarks, enqueue=False)

    assert import_titles('Research', 'Tutorial').created == 2
    db = resource_service.database
    catalog, discovery = CatalogService(db), DiscoveryService(db)
    items = {item['title']: item['id'] for item in catalog.list(CatalogQuery.create(sources=['resources']))['items']}
    anchor, other = items['Research'], items['Tutorial']
    assert not discovery.related_items(anchor)

    assert import_titles('Deep Learning', '神經網路').duplicates == 2
    assert '深度學習' in catalog.get(anchor)['tags'] and '深度學習' in catalog.get(other)['tags']
    assert not discovery.related_items(anchor)
    assert discovery.rebuild_item_relations()['relations'] == 0

    ClassificationService(db).replace_tags(anchor, ['深度學習', '手動新增'])
    assert import_titles('Gcal', '神經網路').duplicates == 2
    assert set(catalog.get(anchor)['tags']) == {'深度學習', '手動新增', '行事曆'}
    assert set(catalog.get(anchor)['classification']['user_tags']) == {'手動新增', '深度學習'}
    assert not discovery.related_items(anchor)


def test_find_similar_uses_explainable_tag_and_type_overlap(resource_service):
    first = resource_service.create_url(
        "https://example.com/similar-a", title="Knowledge Architecture", enqueue=False
    )["resource"]
    second = resource_service.create_url(
        "https://example.org/similar-b", title="Knowledge Workflow", enqueue=False
    )["resource"]
    resource_service.create_url(
        "https://unrelated.example/similar-c", title="Cooking", enqueue=False
    )
    resource_service.replace_tags(first["id"], ["knowledge-base"])
    resource_service.replace_tags(second["id"], ["knowledge-base"])
    similar = resource_service.repository.find_similar(first["id"])
    assert similar[0]["id"] == second["id"]


def test_import_retries_failed_projection_without_duplicate_jobs(resource_service, tmp_path, monkeypatch):
    from src.flowinone.catalog.sync import CatalogSyncService

    path = tmp_path / 'bookmarks.html'
    path.write_text('<DL><DT><A HREF="https://example.org/retry">Retry</A></DL>', encoding='utf-8')
    service = resource_service
    with monkeypatch.context() as patch:
        def fail(*args):
            raise RuntimeError('synthetic projection failure')
        patch.setattr(CatalogSyncService, '_sync_resources', fail)
        with pytest.raises(RuntimeError, match='Catalog'):
            service.import_file_if_changed(path)
    assert CatalogService(service.database).count() == 0
    jobs = service.jobs.counts()
    assert jobs['pending'] > 0
    assert service.import_file_if_changed(path)['changed']
    assert CatalogService(service.database).count() == 1
    assert service.jobs.counts() == jobs
    assert not service.import_file_if_changed(path)['changed']


def test_import_never_marks_replacement_as_processed(resource_service, tmp_path, monkeypatch):
    path = tmp_path / 'bookmarks.html'
    path.write_text('<DL><DT><A HREF="https://example.org/first">First</A></DL>', encoding='utf-8')
    original = resource_service.import_records

    def replace_after_read(*args, **kwargs):
        path.write_text('<DL><DT><A HREF="https://example.org/second">Second</A></DL>', encoding='utf-8')
        return original(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(resource_service, 'import_records', replace_after_read)
        resource_service.import_file(path, enqueue=False)
    assert resource_service.import_file_if_changed(path, enqueue=False)['changed']
    assert CatalogService(resource_service.database).count() == 2


def test_single_resource_projection_uses_binding_index(resource_service):
    from sqlalchemy import event

    db = resource_service.database
    plans = []

    @event.listens_for(db.engine, 'before_cursor_execute')
    def capture(conn, cursor, statement, parameters, context, executemany):
        if 'FROM bookmark_bindings b JOIN catalog_items i' in statement:
            plans.extend(row[3] for row in conn.connection.driver_connection.execute(
                'EXPLAIN QUERY PLAN ' + statement, parameters))

    resource_service.create_url('https://example.org/one', enqueue=False)
    assert any('idx_bookmark_binding_resource' in step for step in plans), plans
