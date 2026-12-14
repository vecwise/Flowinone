"""Chrome-only personal archive state never rewrites another origin."""
from pathlib import Path

import pytest
from bs4 import BeautifulSoup
from sqlalchemy import text

from run import create_app
from src.flowinone.catalog.bookmark_archive import BookmarkArchiveService
from src.flowinone.catalog.browse import CatalogService
from src.flowinone.catalog.discovery import DiscoveryService
from src.flowinone.catalog.presentation import visible_items
from src.flowinone.catalog.query import CatalogQuery
from src.flowinone.catalog.sync import CatalogSyncService
from src.flowinone.catalog.workbench import bookmark_folder_tree, library_counts
from src.flowinone.resource_library.database import get_resource_database


@pytest.fixture
def library(tmp_path, monkeypatch):
    monkeypatch.setattr('src.flowinone.catalog.blueprint.is_eagle_available', lambda: False)
    monkeypatch.setattr('src.flowinone.catalog.presentation.resolve_bookmark_ids', lambda *args: [])
    app = create_app({'TESTING': True, 'FLOWINONE_RESOURCE_DB_PATH': str(tmp_path / 'library.db'),
        'FLOWINONE_CATALOG_SYNC_INLINE': False, 'FLOWINONE_RESOURCE_LINK_THUMBNAILS': False})
    db = get_resource_database(Path(app.config['FLOWINONE_RESOURCE_DB_PATH']))
    sync = CatalogSyncService(db)
    ids = {}
    with db.write_transaction() as conn:
        for name, source in [('book', 'bookmarks'), ('shared', 'bookmarks'), ('resource', 'resources'), ('local', 'local')]:
            ids[name] = sync._upsert(conn, identity_key=f'url:{name}', source_kind=source, source_key=name,
                item_type='image' if source == 'local' else 'web_page', title=f'Design {name}',
                original_url=f'https://example.com/{name}', detail_uri=f'https://example.com/{name}',
                tags=(('design', 'source'),), metadata={'folder_path': 'Bookmarks Bar / Design / Reading'})
        sync._upsert(conn, identity_key='url:shared', source_kind='resources', source_key='shared-resource',
            item_type='article', title='Design shared', original_url='https://example.com/shared',
            detail_uri='/resources/shared/', tags=(('design', 'source'),), prefer=True)
    catalog = CatalogService(db)
    catalog.record_event(ids['book'], 'favorite')
    catalog.record_event(ids['shared'], 'favorite')
    return app, db, ids


def test_archive_filters_only_bookmark_origins_and_preserves_content_state_and_search(library):
    app, db, ids = library
    catalog = CatalogService(db)
    before = {}
    with db.engine.connect() as conn:
        for table in ('catalog_items', 'catalog_origins', 'item_user_state', 'catalog_item_tags', 'catalog_fts'):
            before[table] = conn.execute(text(f'SELECT * FROM {table} ORDER BY 1')).all()
    # Warm an independently cached query before changing state.
    q = CatalogQuery.create(sources=['bookmarks'], q='design', favorite=True)
    assert catalog.list(q)['total_estimate'] == 2
    archive = BookmarkArchiveService(db)
    archive.set_archived(ids['book'], True)
    archive.set_archived(ids['shared'], True)
    assert catalog.list(q)['total_estimate'] == 0
    active = catalog.list(CatalogQuery.create(q='design'))
    assert {item['id'] for item in active['items']} == {ids['shared'], ids['resource'], ids['local']}
    shared = next(item for item in active['items'] if item['id'] == ids['shared'])
    assert shared['sources'] == ['resources']
    decorated = visible_items(catalog, {'items': [shared]}, CatalogQuery.create())
    assert decorated[0]['launch_source'] == 'resources'
    assert decorated[0]['resource_detail_uri'] == '/resources/shared/'
    archived = catalog.list(CatalogQuery.create(archive='archived', sources=['bookmarks']))
    assert {item['id'] for item in archived['items']} == {ids['book'], ids['shared']}
    assert catalog.list(CatalogQuery.create(archive='archived', sources=['resources']))['total_estimate'] == 0
    assert library_counts(db, ['bookmarks', 'resources', 'local']) == {'all': 3, 'favorites': 1, 'unviewed': 3, 'archived': 2}
    # Source-owned records, tags, favorites, FTS and content rows are untouched.
    with db.engine.connect() as conn:
        for table, rows in before.items():
            assert conn.execute(text(f'SELECT * FROM {table} ORDER BY 1')).all() == rows, table
    archive.set_archived(ids['book'], False)
    assert catalog.list(q)['total_estimate'] == 1
    assert catalog.get(ids['book'])['favorite']


def test_archive_api_preview_and_saved_queries_are_strict_and_source_aware(library):
    app, db, ids = library
    client = app.test_client()
    path = f"/api/catalog/items/{ids['shared']}/bookmark-archive"
    assert client.post(path, json={'archived': 'true'}).status_code == 400
    assert client.post(f"/api/catalog/items/{ids['resource']}/bookmark-archive", json={'archived': True}).status_code == 404
    assert client.post(path, json={'archived': True}).get_json()['bookmark_archived'] is True
    assert client.get(f"/api/catalog/items/{ids['shared']}?source=bookmarks").status_code == 404
    assert client.get(f"/api/catalog/items/{ids['shared']}?source=resources").get_json()['launch_source'] == 'resources'
    archived = client.get(f"/api/catalog/items/{ids['shared']}?source=bookmarks&archive=archived").get_json()
    assert archived['bookmark_archived'] and archived['launch_source'] == 'bookmarks'
    saved = CatalogService(db).save_search('Archived', {'sources': ['bookmarks'], 'archive': 'archived'})
    assert 'archive=archived' in client.get(f"/navigator/views/{saved['id']}/").location
    assert client.post(path, json={'archived': False}).status_code == 200


def test_folder_counts_recommendations_and_direct_chrome_view_exclude_archived_sources(library, monkeypatch):
    app, db, ids = library
    archive = BookmarkArchiveService(db)
    archive.set_archived(ids['book'], True)
    catalog = CatalogService(db)
    assert catalog.folder_children()[0]['count'] == 1
    assert catalog.folder_children(archive='archived')[0]['count'] == 1
    assert bookmark_folder_tree(db)[0]['children'][0]['children'][0]['count'] == 1
    related = DiscoveryService(db).related_items(ids['resource'], context=CatalogQuery.create(sources=['bookmarks']))
    assert ids['book'] not in {item['id'] for item in related}
    monkeypatch.setattr('src.flowinone.web.common.compute_feature_flags', lambda: {'chrome': True})
    monkeypatch.setattr('src.flowinone.web.chrome.get_chrome_bookmarks', lambda *args: ({'name': 'Chrome'}, [
        {'media_type': 'bookmark', 'url': 'https://example.com/book', 'name': 'Archived'},
        {'media_type': 'bookmark', 'url': 'https://example.com/shared', 'name': 'Active'},
    ]))
    page = BeautifulSoup(app.test_client().get('/chrome/bookmark_bar/').data, 'html.parser')
    assert [card.h3.get_text() for card in page.select('.gallery-card')] == ['Active']


def test_workbench_keeps_full_folder_tree_and_retired_ui_uses_baseline(library):
    app, db, ids = library
    with db.write_transaction() as conn:
        for index in range(35):
            CatalogSyncService(db)._upsert(conn, identity_key='url:book', source_kind='bookmarks',
                source_key=f'copy-{index}', item_type='web_page', title='Design book',
                original_url='https://example.com/book', detail_uri='https://example.com/book',
                metadata={'folder_path': f'Bookmarks Bar / Group {index} / Child'})
    tree = bookmark_folder_tree(db)
    assert tree[0]['count'] == 2  # Duplicated URLs in many folders count once at the parent.
    assert len(tree[0]['children']) == 36
    page = BeautifulSoup(app.test_client().get('/navigator/?source=bookmarks&ui=workbench').data, 'html.parser')
    assert page.select_one('.app-nav #navigator-query #navigator-q')
    assert len(page.select('[data-folder-node]')) == 73  # Includes the expandable Chrome root.
    assert len(page.select('#navigator-query')) == len(page.select('#navigator-q')) == 1
    retired = BeautifulSoup(app.test_client().get('/navigator/?ui=curator&q=design').data, 'html.parser')
    assert retired.html['data-ui'] == 'baseline'
    assert retired.select_one('#navigator-q')['value'] == 'design'
    assert not retired.select('option[value="curator"]')
