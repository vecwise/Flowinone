"""Inventory counts include retained records that browsing intentionally excludes."""
from pathlib import Path

import pytest
from bs4 import BeautifulSoup
from sqlalchemy import text

from run import create_app
from src.flowinone.catalog.inventory import InventoryService
from src.flowinone.catalog.sync import CatalogSyncService
from src.flowinone.resource_library.database import get_resource_database


@pytest.fixture
def inventory_library(tmp_path, monkeypatch):
    monkeypatch.setattr('src.flowinone.web.common.compute_feature_flags', lambda: {'db': True, 'eagle': False, 'chrome': False})
    app = create_app({'TESTING': True, 'FLOWINONE_RESOURCE_DB_PATH': str(tmp_path / 'inventory.db'),
                      'FLOWINONE_CATALOG_SYNC_INLINE': False, 'FLOWINONE_RESOURCE_LINK_THUMBNAILS': False})
    db = get_resource_database(Path(app.config['FLOWINONE_RESOURCE_DB_PATH']))
    sync, ids = CatalogSyncService(db), {}
    with db.write_transaction() as conn:
        for name, source in [('shared', 'bookmarks'), ('local', 'local'), ('hidden', 'eagle'), ('stale', 'local')]:
            ids[name] = sync._upsert(conn, identity_key=f'test:{name}', source_kind=source, source_key=name,
                title=f'Inventory {name}', item_type='image' if source in {'local', 'eagle'} else 'web_page',
                original_url=f'https://example.com/{name}', metadata={'folder_path': 'Work / Design'})
        sync._upsert(conn, identity_key='test:shared', source_kind='resources', source_key='resource-shared',
                     title='Inventory shared', item_type='article', original_url='https://example.com/shared')
        conn.execute(text('INSERT INTO catalog_bookmark_archives VALUES(:id,:now)'), {'id': ids['shared'], 'now': '2026-10-21T01:00:00Z'})
        conn.execute(text('INSERT INTO item_user_state(catalog_item_id,hidden,updated_at) VALUES(:id,1,:now)'), {'id': ids['hidden'], 'now': '2026-10-21'})
        conn.execute(text('UPDATE catalog_origins SET stale=1 WHERE catalog_item_id=:id'), {'id': ids['stale']})
        conn.execute(text('UPDATE catalog_items SET is_deleted=1 WHERE id=:id'), {'id': ids['stale']})
    return app, db, ids


def test_inventory_counts_deduplicate_and_retain_all_states(inventory_library):
    app, db, ids = inventory_library
    result = InventoryService(db).overview()
    assert result['counts'] == {'total': 4, 'archived': 1, 'hidden': 1, 'stale': 1, 'normal': 2, 'unavailable': 0}
    counts = {source['key']: source['count'] for source in result['sources']}
    assert counts == {'local': 2, 'eagle': 1, 'bookmarks': 1, 'resources': 1}
    assert set(item['id'] for item in result['items']) == set(ids.values())
    assert not any(source['complete'] for source in result['sources'])


def test_inventory_filters_sort_and_source_membership(inventory_library):
    _, db, ids = inventory_library
    service = InventoryService(db)
    assert service.overview({'source': 'resources'})['items'][0]['sources'] == ['bookmarks', 'resources']
    assert service.overview({'status': 'stale'})['items'][0]['id'] == ids['stale']
    assert service.overview({'q': "%' OR 1=1 --"})['total'] == 0
    assert service.overview({'type': 'image', 'q': 'local'})['total'] == 1
    assert service.overview({'page': 'invalid', 'sort': 'unsafe'})['page'] == 1
    assert service.overview({'source': 'bookmarks'})['counts']['total'] == 4


def test_overview_independent_of_browse_cookie_and_never_syncs(inventory_library, monkeypatch):
    app, db, ids = inventory_library
    def unexpected(*args, **kwargs):
        pytest.fail('inventory must not read external sources or start sync')
    monkeypatch.setattr(CatalogSyncService, 'sync', unexpected)
    monkeypatch.setattr('src.flowinone.catalog.eagle_library.get_eagle_catalog_source', unexpected)
    client = app.test_client()
    client.set_cookie('flowinone_browse_sources', 'local')
    response = client.get('/library/overview/')
    assert response.status_code == 200
    page = BeautifulSoup(response.data, 'html.parser')
    assert len(page.select('[data-inventory-item]')) == 4
    assert page.select_one('.inventory-result-count').get_text(strip=True).startswith('符合條件4筆／全部 4 筆')
    assert '完整性未知' in page.get_text()
    assert page.select_one('[name="source"] option[selected]') is None


def test_inventory_pagination_is_bounded_and_stable(inventory_library):
    _, db, _ = inventory_library
    with db.write_transaction() as conn:
        sync = CatalogSyncService(db)
        for index in range(53):
            sync._upsert(conn, identity_key=f'page:{index}', source_kind='local', source_key=f'page:{index}',
                         title=f'Page {index:03}', item_type='image')
    first = InventoryService(db).overview({'sort': 'title'})
    second = InventoryService(db).overview({'sort': 'title', 'page': 2})
    assert first['total'] == 57 and len(first['items']) == 50 and len(second['items']) == 7
    assert not set(item['id'] for item in first['items']) & set(item['id'] for item in second['items'])
    assert InventoryService(db).overview({'page': 999})['page'] == 2


def test_detail_includes_hidden_stale_and_all_origins_without_unsafe_links(inventory_library):
    app, db, ids = inventory_library
    with db.write_transaction() as conn:
        conn.execute(text('UPDATE catalog_origins SET detail_uri=:url WHERE catalog_item_id=:id'),
                     {'url': 'javascript:alert(1)', 'id': ids['shared']})
        conn.execute(text('UPDATE catalog_items SET title=:title WHERE id=:id'),
                     {'title': '<script>bad()</script>', 'id': ids['shared']})
    client = app.test_client()
    response = client.get(f"/library/items/{ids['shared']}/?panel=1")
    assert response.status_code == 200
    page = BeautifulSoup(response.data, 'html.parser')
    assert len(page.select('.inventory-origin')) == 2
    assert page.select_one('script') is None
    assert page.h2.get_text() == '<script>bad()</script>'
    assert page.select('a[href^="javascript:"]') == []
    assert client.get(f"/library/items/{ids['hidden']}/").status_code == 200
    stale = BeautifulSoup(client.get(f"/library/items/{ids['stale']}/?panel=1").data, 'html.parser')
    assert not stale.select('.inventory-origin a')
    assert stale.select_one('a[href="/library/modes/"]')
    assert client.get('/library/items/missing/').status_code == 404


def test_management_home_is_inventory_and_offline_sources_retain_counts(inventory_library):
    app, db, ids = inventory_library
    client = app.test_client()
    client.set_cookie('flowinone_browse_sources', 'local')
    with db.write_transaction() as conn:
        conn.execute(text("INSERT INTO catalog_sync_state(source_kind,status,item_count,error_message,synced_at) VALUES('eagle','failed',1,'offline','2026-10-21T01:00:00Z')"))
    home = BeautifulSoup(client.get('/home/').data, 'html.parser')
    entry = home.select_one('.app-nav a.app-settings[aria-label=設定與管理]')
    assert entry is not None
    response = client.get(entry['href'], follow_redirects=True)
    assert response.status_code == 200 and response.request.path == '/library/'
    page = BeautifulSoup(response.data, 'html.parser')
    assert len(page.select('[data-inventory-item]')) == 4
    assert page.select_one('.mode-tabs [aria-current="page"]').get_text() == '收藏總覽'
    assert not page.select_one('#catalog-incremental-sync')
    assert page.select_one('a[href="/library/sources/"]')
    assert '來源暫停・保留索引' in page.get_text()
    assert '2026-10-21 09:00 UTC+8' in page.get_text()
    paused = BeautifulSoup(client.get('/library/?status=unavailable').data, 'html.parser')
    assert {row['data-inventory-item'] for row in paused.select('[data-inventory-item]')} == {ids['shared'], ids['hidden']}
    panel = BeautifulSoup(client.get(f"/library/items/{ids['hidden']}/?panel=1").data, 'html.parser')
    assert '來源暫停' in panel.get_text() and not panel.select('.inventory-origin a')


@pytest.mark.parametrize('width', [1280, 1440])
@pytest.mark.parametrize('ui', ['baseline', 'workbench'])
def test_inventory_desktop_detail_preserves_position(inventory_library, width, ui):
    from threading import Thread
    from werkzeug.serving import make_server
    playwright = pytest.importorskip('playwright.sync_api')
    app, db, _ = inventory_library
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with playwright.sync_playwright() as p:
            try:
                browser = p.chromium.launch(channel='chrome', headless=True)
            except playwright.Error as exc:
                pytest.skip(f'Chrome required for desktop checks: {exc}')
            page = browser.new_page(viewport={'width': width, 'height': 900})
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.goto(f'http://127.0.0.1:{server.server_port}/library/overview/?source=local&sort=title&ui={ui}', wait_until='networkidle')
            assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
            trigger = page.locator('[data-inventory-detail]').first
            trigger.scroll_into_view_if_needed()
            position = page.evaluate('window.scrollY')
            url = page.url
            trigger.click()
            page.locator('.inventory-detail-dialog .inventory-origin').first.wait_for()
            assert page.locator('dialog[data-inventory-dialog]').evaluate('(node) => node.open')
            page.keyboard.press('Escape')
            assert not page.locator('dialog[data-inventory-dialog]').evaluate('(node) => node.open')
            assert page.url == url and page.evaluate('window.scrollY') == position
            assert trigger.evaluate('(node) => node === document.activeElement')
            trigger.press('Enter')
            page.locator('.inventory-detail-dialog .inventory-origin').first.wait_for()
            page.locator('[data-inventory-close]').click()
            page.locator('.inventory-column-options summary').click()
            page.locator('[data-inventory-column-toggle="location"]').uncheck()
            assert not page.locator('thead [data-inventory-column="location"]').is_visible()
            page.reload(wait_until='networkidle')
            assert not page.locator('thead [data-inventory-column="location"]').is_visible()
            page.locator('.inventory-column-options summary').click()
            page.locator('[data-inventory-columns-reset]').click()
            assert page.locator('thead [data-inventory-column="location"]').is_visible()
            page.locator('.inventory-column-options summary').click()
            page.locator('[data-inventory-select-all]').check()
            assert page.locator('[data-inventory-selected-count]').inner_text() == '已選取 2 筆'
            assert not page.locator('[data-inventory-action="archive"]').is_visible()
            with page.expect_navigation(wait_until='networkidle'):
                page.locator('[data-inventory-action="favorite"]').click()
            assert 'source=local' in page.url
            assert page.locator('html').get_attribute('data-ui') == ui
            assert page.locator('.resource-alert').is_visible()
            assert page.locator('[data-inventory-select][data-favorite="1"]').count() == 2
            page.go_back(wait_until='networkidle')
            assert page.locator('[data-inventory-select]:checked').count() == 2
            assert page.locator('[data-inventory-batch-toolbar]').is_visible()
            assert page.locator('[data-inventory-selected-count]').inner_text() == '已選取 2 筆'
            with page.expect_navigation(wait_until='networkidle'):
                page.locator('[data-inventory-action="unfavorite"]').click()
            assert page.locator('[data-inventory-select][data-favorite="0"]').count() == 2
            assert not errors
            browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=3)


def test_inventory_batch_is_atomic_and_source_owned_content_is_unchanged(inventory_library):
    from src.flowinone.catalog.inventory_commands import apply_inventory_action
    app, db, ids = inventory_library
    with db.engine.connect() as conn:
        origins = conn.execute(text('SELECT * FROM catalog_origins ORDER BY id')).all()
    apply_inventory_action(db, [ids['shared'], ids['local']], 'favorite')
    assert all(InventoryService(db).get(ids[key])['favorite'] for key in ['shared', 'local'])
    apply_inventory_action(db, [ids['shared']], 'restore')
    assert not InventoryService(db).get(ids['shared'])['archived']
    with pytest.raises(ValueError, match='只適用'):
        apply_inventory_action(db, [ids['shared'], ids['local']], 'archive')
    assert not InventoryService(db).get(ids['shared'])['archived']
    apply_inventory_action(db, [ids['shared']], 'archive')
    assert InventoryService(db).get(ids['shared'])['archived']
    apply_inventory_action(db, [ids['shared'], ids['local']], 'hide')
    assert InventoryService(db).get(ids['local'])['hidden']
    apply_inventory_action(db, [ids['shared'], ids['local']], 'unhide')
    with pytest.raises(ValueError, match='不存在'):
        apply_inventory_action(db, [ids['shared'], 'missing'], 'unfavorite')
    assert InventoryService(db).get(ids['shared'])['favorite']
    with db.engine.connect() as conn:
        assert conn.execute(text('SELECT * FROM catalog_origins ORDER BY id')).all() == origins
    for selection, action in [([], 'favorite'), ([ids['local']]*51, 'hide'), ([ids['local']], 'delete')]:
        with pytest.raises(ValueError):
            apply_inventory_action(db, selection, action)


def test_inventory_slow_batch_response_does_not_submit_twice(inventory_library):
    from threading import Thread
    from urllib.parse import parse_qs
    from werkzeug.serving import make_server
    playwright = pytest.importorskip('playwright.sync_api')
    app, db, ids = inventory_library
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with playwright.sync_playwright() as p:
            try:
                browser = p.chromium.launch(channel='chrome', headless=True)
            except playwright.Error as exc:
                pytest.skip(f'Chrome required for desktop checks: {exc}')
            page = browser.new_page(viewport={'width': 1280, 'height': 900})
            page.goto(f'http://127.0.0.1:{server.server_port}/library/?source=local&ui=workbench', wait_until='networkidle')
            page.locator(f'[data-inventory-select][value="{ids["local"]}"]').check()
            pending = []

            def delay_response(route):
                # Execute the real POST; hold only its response to reproduce a
                # second click while the first operation is already committed.
                pending.append((route, route.fetch(max_redirects=0)))

            page.route('**/library/batch/', delay_response)
            button = page.locator('[data-inventory-action="favorite"]')
            button.scroll_into_view_if_needed()
            bounds = button.bounding_box()
            x, y = bounds['x'] + bounds['width'] / 2, bounds['y'] + bounds['height'] / 2
            page.mouse.click(x, y)
            page.wait_for_timeout(200)
            page.mouse.click(x, y)
            page.wait_for_timeout(200)
            assert len(pending) == 1
            payload = parse_qs(pending[0][0].request.post_data)
            assert payload['action'] == ['favorite']
            assert payload['item_id'] == [ids['local']]
            with db.engine.connect() as conn:
                assert conn.execute(text("SELECT COUNT(*) FROM catalog_events WHERE catalog_item_id=:id AND event_type='favorite'"),
                                    {'id': ids['local']}).scalar() == 1
            with page.expect_navigation(wait_until='networkidle'):
                pending[0][0].fulfill(response=pending[0][1])
            assert page.locator('.resource-alert.is-success').is_visible()
            assert page.locator(f'[data-inventory-select][value="{ids["local"]}"]').get_attribute('data-favorite') == '1'
            assert page.locator('html').get_attribute('data-ui') == 'workbench'
            browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=3)


def test_batch_form_csrf_context_and_safe_redirect(inventory_library):
    app, db, ids = inventory_library
    client = app.test_client()
    page = BeautifulSoup(client.get('/library/?source=local').data, 'html.parser')
    token = page.select_one('#inventory-batch input[name="csrf_token"]')['value']
    assert client.post('/library/batch/', data={'item_id': ids['local'], 'action': 'favorite'}).status_code == 403
    response = client.post('/library/batch/', data={'csrf_token': token, 'item_id': ids['local'], 'action': 'favorite',
                                                   'return_to': '/library/?source=local&sort=title#inventory-items'})
    assert response.status_code == 303
    assert response.location == '/library/?source=local&sort=title#inventory-items'
    assert '已完成' in client.get(response.location).get_data(as_text=True)
    response = client.post('/library/batch/', data={'csrf_token': token, 'item_id': ids['local'], 'action': 'hide',
                                                   'return_to': 'https://example.com/'})
    assert response.location == '/library/'
    assert client.post('/library/batch/', data={'csrf_token': token, 'item_id': ids['local'], 'action': 'archive'}).status_code == 400


def test_partial_stale_origin_is_visible_even_with_a_live_other_source(inventory_library):
    _, db, ids = inventory_library
    with db.write_transaction() as conn:
        conn.execute(text("UPDATE catalog_origins SET stale=1 WHERE catalog_item_id=:id AND source_kind='bookmarks'"), {'id': ids['shared']})
    result = InventoryService(db).overview({'status': 'stale'})
    assert result['counts']['stale'] == 2
    assert {item['id'] for item in result['items']} == {ids['shared'], ids['stale']}
    assert 'stale' in InventoryService(db).get(ids['shared'])['statuses']
    assert any(origin['source_kind'] == 'resources' and not origin['stale'] for origin in InventoryService(db).get(ids['shared'])['origins'])


def test_wrong_eagle_library_keeps_inventory_but_blocks_launch(inventory_library, monkeypatch):
    app, db, ids = inventory_library
    monkeypatch.setattr('src.flowinone.web.common.compute_feature_flags', lambda: {'db': True, 'chrome': True, 'eagle': True})
    monkeypatch.setattr('src.flowinone.catalog.eagle_library.EagleLibraryService.visibility', lambda self: {'allowed': False, 'state': 'different'})
    page = BeautifulSoup(app.test_client().get(f"/library/items/{ids['hidden']}/?panel=1").data, 'html.parser')
    assert '來源暫停' in page.get_text() and not page.select('.inventory-origin a')
    assert len(BeautifulSoup(app.test_client().get('/library/').data, 'html.parser').select('[data-inventory-item]')) == 4


@pytest.mark.parametrize('surface', ['single', 'batch', 'archive'])
def test_personal_changes_roll_back_if_revision_write_fails(inventory_library, monkeypatch, surface):
    from src.flowinone.catalog.browse import CatalogService
    from src.flowinone.catalog.bookmark_archive import BookmarkArchiveService
    from src.flowinone.catalog.inventory_commands import apply_inventory_action
    _, db, ids = inventory_library
    tables = ('item_user_state', 'catalog_events', 'catalog_bookmark_archives')
    with db.engine.connect() as conn:
        before = {table: conn.execute(text(f'SELECT * FROM {table} ORDER BY 1')).all() for table in tables}
    def failed_revision(*args, **kwargs):
        raise RuntimeError('revision write failed')
    monkeypatch.setattr(CatalogService, 'mark_browse_data_changed', failed_revision)
    with pytest.raises(RuntimeError, match='revision write failed'):
        if surface == 'single':
            CatalogService(db).record_event(ids['local'], 'favorite')
        elif surface == 'batch':
            apply_inventory_action(db, [ids['local'], ids['shared']], 'hide')
        else:
            BookmarkArchiveService(db).set_archived(ids['shared'], False)
    with db.engine.connect() as conn:
        for table in tables:
            assert conn.execute(text(f'SELECT * FROM {table} ORDER BY 1')).all() == before[table]
