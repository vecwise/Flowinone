"""Live source batches share Catalog visibility without losing their own entries."""
from copy import deepcopy
from threading import Thread
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup
import pytest
from sqlalchemy import text

from run import create_app
from src.flowinone.catalog.browse import CatalogService
from src.flowinone.catalog.classification import ClassificationService
from src.flowinone.catalog.bookmark_archive import BookmarkArchiveService
from src.flowinone.catalog.query import CatalogQuery
from src.flowinone.catalog.source_records import filter_source_records
from src.flowinone.catalog.sync import CatalogSyncService
from src.flowinone.resource_library.canonical import normalize_resource_url
from src.flowinone.resource_library.database import get_resource_database
from src.flowinone import config


@pytest.fixture
def library(tmp_path, monkeypatch, automatic_eagle, automatic_local):
    monkeypatch.setattr('src.flowinone.web.common.compute_feature_flags',
                        lambda: {'db': True, 'eagle': True, 'chrome': True, 'youtube': True})
    monkeypatch.setattr('src.flowinone.catalog.eagle_library.EagleLibraryService.visibility',
                        lambda self: {'allowed': True})
    monkeypatch.setattr('src.flowinone.catalog.folders.get_eagle_catalog_folders', lambda **_: ('legacy', {}))
    monkeypatch.setattr('src.flowinone.config.DB_route_external', str(tmp_path / 'external'))
    monkeypatch.setattr('src.flowinone.config.DB_route_internal', str(tmp_path / 'internal'))
    app = create_app({'TESTING': True, 'FLOWINONE_RESOURCE_DB_PATH': str(tmp_path / 'sources.db'),
                      'FLOWINONE_CATALOG_SYNC_INLINE': False, 'FLOWINONE_RESOURCE_LINK_THUMBNAILS': False})
    db = get_resource_database(tmp_path / 'sources.db')
    sync, batches, ids = CatalogSyncService(db), {}, {}
    for source in ('local', 'bookmarks', 'eagle'):
        batch = []
        with db.write_transaction() as conn:
            for status in ('active', 'hidden', 'stale', 'deleted', 'wrong-mode', 'archived', 'fresh'):
                key, path = f'{source}-{status}', f'live/{status}.png'
                url = (f'/image/{path}?src=external' if source == 'local' else
                       f'/EAGLE_image/{key}/' if source == 'eagle' else
                       f'https://Example.test/{status}/?utm_source=source#fragment')
                record = {'name': 'Live ' + status, 'url': url,
                          'media_type': 'bookmark' if source == 'bookmarks' else 'image',
                          'thumbnail_route': '/static/default_thumbnail.svg', 'description': 'Live description'}
                # Local folder entries really omit ids; Chrome ids identify thumbnails.
                if source != 'local':
                    record['id'] = key if source == 'eagle' else 'thumbnail-' + status
                batch.append(record)
                if status != 'fresh':
                    ids[key] = sync._upsert(conn, identity_key=key, source_kind=source, source_key=key,
                        source_path=path if source == 'local' else None,
                        title='Indexed ' + status, item_type='web_page' if source == 'bookmarks' else 'image',
                        original_url=normalize_resource_url(url) if source == 'bookmarks' else None,
                        detail_uri=url, metadata={'folder_path': 'hin' if status == 'wrong-mode' else 'Work / Live'})
        catalog = CatalogService(db)
        catalog.record_event(ids[f'{source}-hidden'], 'hide')
        ClassificationService(db).update(ids[f'{source}-wrong-mode'], {'browse_mode': ['NSFW']})
        with db.write_transaction() as conn:
            conn.execute(text('UPDATE catalog_origins SET stale=1 WHERE catalog_item_id=:id'), {'id': ids[f'{source}-stale']})
            conn.execute(text('UPDATE catalog_items SET is_deleted=1 WHERE id=:id'), {'id': ids[f'{source}-deleted']})
        if source == 'bookmarks':
            # Other origins of this item must not rescue an archived Chrome entry.
            with db.write_transaction() as conn:
                sync._upsert(conn, identity_key='bookmarks-archived', source_kind='resources', source_key='resource-copy',
                             title='Resource copy', item_type='web_page', detail_uri='/resources/copy/')
            BookmarkArchiveService(db).set_archived(ids['bookmarks-archived'], True)
        batches[source] = batch
    calls = []
    def loader(source):
        def load(*args, **kwargs):
            calls.append((source, args, kwargs))
            if kwargs.get('offset', 0) >= 14:
                return {'name': 'Next batch', 'pagination': {'limit': 7, 'total': 21,
                        'previous_offset': 7, 'next_offset': None}}, [
                            {'id': 'next', 'name': 'Live next', 'media_type': 'image',
                             'url': '/EAGLE_image/next/', 'thumbnail_route': '/static/default_thumbnail.svg'}]
            return {'name': 'Live source', 'pagination': {'limit': 7, 'total': 21,
                    'previous_offset': 0, 'next_offset': 14}}, deepcopy(batches[source])
        return load
    for name in ('get_eagle_images_by_tag', 'get_eagle_images_by_smart_folder_id', 'get_eagle_images_by_folderid', 'search_eagle_items'):
        monkeypatch.setattr('src.flowinone.web.eagle.' + name, loader('eagle'))
    monkeypatch.setattr('src.flowinone.web.eagle.get_subfolders_info', lambda _: [
        {'id': 'child', 'name': 'Child folder', 'media_type': 'folder', 'url': '/EAGLE_folder/child/'}])
    monkeypatch.setattr('src.flowinone.web.eagle.get_eagle_stream_items', lambda **_: deepcopy(batches['eagle']))
    monkeypatch.setattr('src.flowinone.web.local.get_folder_images', loader('local'))
    monkeypatch.setattr('src.flowinone.web.chrome.get_chrome_bookmarks', loader('bookmarks'))
    monkeypatch.setattr('src.flowinone.web.chrome.get_chrome_youtube_bookmarks', loader('bookmarks'))
    return app, db, batches, ids, calls


@pytest.mark.parametrize('source,path', [
    ('local', '/both/live/?src=external&view=reader&ui=workbench'),
    ('bookmarks', '/chrome/bookmark_bar/?mode=focus-work&ui=workbench'),
    ('bookmarks', '/chrome_youtube/?view=list'),
    ('eagle', '/EAGLE_tag/art/?offset=7&limit=7&view=list&ui=workbench'),
    ('eagle', '/EAGLE_smart_folder/smart/?offset=7&limit=7'),
    ('eagle', '/EAGLE_folder/root/?offset=0&limit=7'),
    ('eagle', '/EAGLE_stream/?offset=7&limit=7&view=list'),
    ('eagle', '/search?query=needle&offset=7&limit=7'),
])
def test_live_pages_use_catalog_visibility_and_keep_source_links(library, source, path):
    app, db, batches, ids, calls = library
    response = app.test_client().get(path)
    assert response.status_code == 200
    page = BeautifulSoup(response.data, 'html.parser')
    content = [card for card in page.select('.gallery-card') if card['data-card-type'] != 'folder']
    expected = ['Live active', 'Live fresh'] if source == 'bookmarks' else ['Live active', 'Live archived', 'Live fresh']
    if source == 'eagle':
        expected.insert(1, 'Live wrong-mode')
        assert not page.select('#browse-mode-form, #media-browse-scope')
    assert [card.h3.text for card in content] == expected
    # Only indexed candidates use Catalog policy; fresh source items remain available.
    catalog_ids = CatalogService(db).matching_ids(CatalogQuery.create(sources=[source], mode='general'),
        [value for key, value in ids.items() if key.startswith(source + '-')])
    assert catalog_ids == {ids[source + '-active']} | ({ids[source + '-archived']} if source != 'bookmarks' else set())
    assert all('Live description' in card.text for card in content)
    for card in content:
        title = card.h3.text
        live_url = next(record['url'] for record in batches[source] if record['name'] == title)
        link = card.h3.a['href']
        assert urlsplit(link).path == urlsplit(live_url).path
        if source == 'eagle':
            assert parse_qs(urlsplit(link).query)['mode'] == ['nsfw' if title == 'Live wrong-mode' else 'general']
        if source in {'local', 'eagle'}:
            assert parse_qs(urlsplit(link).query)['return_to'] == [path]
        else:
            assert link == live_url and card.h3.a['target'] == '_blank'
    if '/EAGLE_folder/' in path:
        assert page.select_one('a[href="/EAGLE_folder/child/"]')
        assert page.select_one('[data-card-type="folder"] img')['src'] == '/static/collection_general.svg'
    if source == 'bookmarks' and '/chrome/' in path:
        assert calls[-1] == ('bookmarks', ('bookmark_bar', 'focus-work'), {})
    if '/EAGLE_tag/' in path:
        next_url = page.select_one('[data-browse-next]')['href']
        assert parse_qs(urlsplit(next_url).query) == {'offset': ['14'], 'limit': ['7'], 'view': ['list'], 'ui': ['workbench']}


def test_source_exclusion_and_empty_page_keep_safe_paging(library):
    app, db, _, ids, _ = library
    client = app.test_client()
    page = BeautifulSoup(client.get('/EAGLE_tag/art/?limit=7&source=bookmarks').data, 'html.parser')
    assert not page.select('.gallery-card') and not page.select('[data-browse-next]')
    page = BeautifulSoup(client.get('/EAGLE_tag/art/?offset=7&limit=7&ui=workbench&source=eagle&source=local&mode=music').data,
                         'html.parser')
    assert [card.h3.text for card in page.select('.gallery-card')] == [
        'Live active', 'Live wrong-mode', 'Live archived', 'Live fresh']
    next_params = parse_qs(urlsplit(page.select_one('[data-browse-next]')['href']).query)
    assert next_params['offset'] == ['14']
    assert next_params['mode'] == ['music']
    assert set(next_params['source']) == {'eagle', 'local'}


def test_local_root_binding_and_alias_do_not_bypass_hidden_state(library, monkeypatch):
    _, db, _, ids, _ = library
    record = {'name': 'Internal fresh', 'media_type': 'image', 'url': '/image/live/hidden.png?src=internal'}
    assert filter_source_records(db, [record], 'local', 'general') == [record]
    monkeypatch.setattr(config, 'DB_route_internal', config.DB_route_external)
    assert filter_source_records(db, [record], 'local', 'general') == []


def test_large_source_batch_is_bounded_and_never_truncated(library, monkeypatch):
    _, db, _, _, _ = library
    records = []
    with db.write_transaction() as conn:
        sync = CatalogSyncService(db)
        for number in range(205):
            key = f'large-{number}'
            sync._upsert(conn, identity_key=key, source_kind='eagle', source_key=key,
                         title=key, item_type='image', detail_uri=f'/EAGLE_image/{key}/')
            records.append({'id': key, 'name': key, 'media_type': 'image', 'url': f'/EAGLE_image/{key}/'})
    calls, original = [], CatalogService.list
    def observed(self, query, **kwargs):
        calls.append((len(kwargs['candidate_ids']), kwargs['include_facets']))
        return original(self, query, **kwargs)
    monkeypatch.setattr(CatalogService, 'list', observed)
    assert filter_source_records(db, records, 'eagle', 'general') == records
    assert calls == [(100, False), (100, False), (5, False)]


@pytest.mark.parametrize('width', [1280, 1440])
def test_desktop_live_source_filter_view_and_paging_keep_old_urls(library, width):
    from werkzeug.serving import make_server
    playwright = pytest.importorskip('playwright.sync_api')
    app, _, _, _, _ = library
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(channel='chrome', headless=True)
            page = browser.new_page(viewport={'width': width, 'height': 900})
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.route('**/api/bookmark-thumbnails/**', lambda route: route.fulfill(json={'items': []}))
            page.route('**/browse-media/**', lambda route: route.fulfill(
                content_type='image/svg+xml', body='<svg xmlns="http://www.w3.org/2000/svg" width="20" height="20"/>'))
            path = '/EAGLE_tag/art/?offset=7&limit=7&ui=workbench'
            page.goto(f'http://127.0.0.1:{server.server_port}' + path, wait_until='networkidle')
            assert page.locator('.gallery-card').count() == 4
            assert page.locator('#browse-mode-form').count() == 0
            nsfw_link = page.locator('.gallery-card h3 a', has_text='Live wrong-mode').get_attribute('href')
            assert parse_qs(urlsplit(nsfw_link).query)['mode'] == ['nsfw']
            assert page.locator('.gallery-card', has_text='Live hidden').count() == 0
            page.locator('[data-browse-filter]').fill('fresh')
            assert page.locator('.gallery-card:visible').count() == 1
            page.locator('[data-browse-filter]').fill('')
            grid = page.locator('[data-gallery-view]')
            playwright.expect(grid).to_have_css('gap', '4px')
            playwright.expect(grid).to_have_css('grid-auto-rows', 'auto')
            page.get_by_role('button', name='瀑布流').press('Enter')
            playwright.expect(grid).to_have_css('gap', '4px')
            playwright.expect(grid).to_have_css('grid-auto-rows', '4px')
            with page.expect_response(lambda response: '/EAGLE_tag/art/' in response.url and
                                      'offset=14' in response.url and 'view=masonry' in response.url):
                page.locator('[data-browse-next]').click()
            page.locator('.gallery-card h3', has_text='Live next').wait_for(state='attached')
            assert page.locator('.gallery-card').count() == 5
            assert page.locator('[data-browse-next]').is_hidden()
            page.locator('[data-gallery-columns-option="1"]').click()
            assert page.locator('[data-gallery-view]').get_attribute('data-gallery-view') == 'list'
            uri = page.locator('.gallery-card h3 a').first.get_attribute('href')
            assert parse_qs(urlsplit(parse_qs(urlsplit(uri).query)['return_to'][0]).query)['view'] == ['list']
            args = parse_qs(urlsplit(page.url).query)
            assert urlsplit(page.url).path == '/EAGLE_tag/art/'
            assert args['offset'] == ['7'] and args['limit'] == ['7'] and args['ui'] == ['workbench']
            assert args['view'] == ['list']
            appended = page.locator('.gallery-card h3', has_text='Live next').locator('a').get_attribute('href')
            context = parse_qs(urlsplit(parse_qs(urlsplit(appended).query)['return_to'][0]).query)
            assert context['offset'] == ['7'] and context['view'] == ['list']
            assert page.locator('.gallery-card').count() == 5
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            assert not errors
            browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=3)


def test_navigation_and_mode_only_guards_keep_their_source_policies(library):
    from src.flowinone.catalog.modes import ModeService
    _, db, batches, ids, _ = library
    directory = {'id': 'eagle-hidden', 'name': 'Indexed folder', 'media_type': 'folder',
                 'url': '/EAGLE_folder/eagle-hidden/', 'thumbnail_route': '/private-cover.jpg'}
    navigable = filter_source_records(db, [directory], 'eagle', 'general')
    assert len(navigable) == 1 and navigable[0]['url'] == directory['url']
    assert navigable[0]['thumbnail_route'] == '/static/collection_general.svg'
    assert directory['thumbnail_route'] == '/private-cover.jpg'  # Leave source-owned records intact.
    hidden = batches['eagle'][1]
    assert filter_source_records(db, [hidden], 'eagle', 'general') == []
    assert ModeService(db).filter_records([hidden], 'eagle', 'general') == [hidden]
