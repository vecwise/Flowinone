"""The career journey uses one bounded Catalog query through every transition."""

import os
from pathlib import Path
from urllib.parse import parse_qs, parse_qsl, urlencode, urlsplit

from bs4 import BeautifulSoup
import pytest
from card_menu_checks import check_card_menu
from sqlalchemy import text

from run import create_app
from src.flowinone.catalog.bookmark_archive import BookmarkArchiveService
from src.flowinone.catalog.browse import CatalogService
from src.flowinone.catalog.query import CatalogQuery
from src.flowinone.catalog.sync import CatalogSyncService
from src.flowinone.resource_library.database import get_resource_database


@pytest.fixture
def career_library(tmp_path, monkeypatch, automatic_eagle, automatic_local):
    monkeypatch.setattr('src.flowinone.web.common.compute_feature_flags',
                        lambda: {'eagle': False, 'chrome': False, 'youtube': False, 'db': False})
    monkeypatch.setattr('src.flowinone.catalog.blueprint.is_eagle_available', lambda: True)
    app = create_app({'TESTING': True, 'FLOWINONE_CATALOG_SYNC_INLINE': False,
                      'FLOWINONE_RESOURCE_DB_PATH': str(tmp_path / 'career.db'),
                      'FLOWINONE_RESOURCE_LINK_THUMBNAILS': False})
    db = get_resource_database(tmp_path / 'career.db', migrate=True)
    sync, ids = CatalogSyncService(db), {}
    records = [
        ('local', 'local', '履歷修改指南', {}, (), '履歷範例與修改建議'),
        ('eagle', 'eagle', 'Resume examples', {}, (), ''),
        ('folder', 'bookmarks', 'Useful checklist', {'folder_path': '工作 / 求職 / 準備'}, (), ''),
        ('tag', 'resources', 'My reading list', {}, (('面試', 'user'),), ''),
        ('outside', 'resources', 'Design reference', {}, (), ''),
        ('cv', 'resources', 'CV computer vision tutorial', {}, (), ''),
        ('resumed', 'resources', 'Video resumed successfully', {}, (), ''),
        ('hidden', 'resources', 'Resume hidden', {}, (), ''),
        ('deleted', 'resources', 'Resume deleted', {}, (), ''),
        ('stale', 'bookmarks', 'Resume stale', {}, (), ''),
        ('archived', 'bookmarks', 'Resume archived', {}, (), ''),
    ]
    with db.write_transaction() as conn:
        for key, source, title, metadata, tags, description in records:
            ids[key] = sync._upsert(conn, identity_key=key, source_kind=source, source_key=key,
                item_type='web_page', title=title, description=description, metadata=metadata, tags=tags,
                original_url=f'https://example.test/{key}', detail_uri=f'https://example.test/{key}',
                captured_at='2026-10-21')
        conn.execute(text('UPDATE catalog_items SET is_deleted=1 WHERE id=:id'), {'id': ids['deleted']})
        conn.execute(text('UPDATE catalog_origins SET stale=1 WHERE catalog_item_id=:id'), {'id': ids['stale']})
    CatalogService(db).record_event(ids['hidden'], 'hide')
    BookmarkArchiveService(db).set_archived(ids['archived'], True)
    return app, app.test_client(), db, ids


def soup(client, path):
    response = client.get(path, follow_redirects=True)
    assert response.status_code == 200
    return BeautifulSoup(response.data, 'html.parser')


def career_url(**kwargs):
    return '/navigator/?' + urlencode({'target': 'collection:career', 'media': 'page', **kwargs})


def result_ids(page):
    return {card['data-navigator-item'] for card in page.select('[data-navigator-item]')}


@pytest.mark.parametrize('ui', ['baseline', 'workbench'])
def test_home_to_mode_to_collection_contains_no_home_items(career_library, ui):
    _app, client, _db, ids = career_library
    home = soup(client, '/?ui=' + ui)
    assert home.select_one('h1').get_text().startswith('General')
    assert not home.select('.gallery-card, [data-navigator-item]')
    mode = soup(client, '/home/general/?ui=' + ui)
    assert mode.select_one('#browse-mode option[selected]').get_text() == 'General'
    assert not mode.select('.gallery-card, [data-navigator-item]')
    collection = soup(client, mode.select_one('[data-collection="career"]')['href'])
    assert collection.select_one('h1').get_text() == '履歷與求職'
    assert result_ids(collection) == {ids[key] for key in ('local', 'eagle', 'folder', 'tag')}
    assert collection.select_one('html')['data-ui'] == ui
    assert not collection.select('.workbench-sidebar')
    assert collection.select_one('#navigator-q')['placeholder'] == '搜尋履歷與求職內的資源'


def test_membership_precedes_paging_counts_and_search(career_library):
    _app, client, db, ids = career_library
    service = CatalogService(db)
    query = CatalogQuery.create(target='collection:career', limit=1, sort='title')
    found = []
    while True:
        page = service.list(query)
        assert page['total_estimate'] == 4
        found += [item['id'] for item in page['items']]
        if not page['next_cursor']:
            break
        query = CatalogQuery.create(**{**query.public_dict(), 'cursor': page['next_cursor']})
    assert len(found) == len(set(found)) == 4
    assert set(found) == {ids[key] for key in ('local', 'eagle', 'folder', 'tag')}
    assert result_ids(soup(client, career_url(q='履歷'))) == {ids['local']}
    assert result_ids(soup(client, career_url(q='修改'))) == {ids['local']}
    assert result_ids(soup(client, career_url(q='面試'))) == {ids['tag']}
    assert not result_ids(soup(client, career_url(q='Design')))
    api = client.get('/api/catalog/items', query_string={'target': 'collection:career', 'q': 'Resume'})
    assert [item['id'] for item in api.json['items']] == [ids['eagle']]
    assert service.matching_ids(query, list(ids.values())) == set(found)


def test_collection_survives_search_sort_clear_sources_and_saved_search(career_library):
    _app, client, db, ids = career_library
    page = soup(client, career_url(q='履歷', limit=1))
    for form in page.select('form.navigator-query, form.catalog-sort'):
        assert form.select_one('input[name="target"]')['value'] == 'collection:career'
    assert page.select_one('form.navigator-query input[name="resume_scroll"]')['value'] == '0'
    assert not any('Collection' in chip.get_text() for chip in page.select('.catalog-filter-chip'))
    for link in page.select('.catalog-clear, .navigator-query-actions a'):
        assert parse_qs(urlsplit(link['href']).query)['target'] == ['collection:career']
        assert result_ids(soup(client, link['href'])) == {ids[key] for key in ('local', 'eagle', 'folder', 'tag')}
    saved = CatalogService(db).save_search('Career', CatalogQuery.create(target='collection:career').public_dict())
    assert result_ids(soup(client, '/navigator/views/' + saved['id'] + '/')) == {ids[key] for key in ('local', 'eagle', 'folder', 'tag')}
    token = page.select_one('#global-source-form input[name="csrf_token"]')['value']
    response = client.post('/browse-sources/', data={
        'csrf_token': token, 'source': ['resources'], 'return_to': career_url(sort='title'),
    })
    assert response.status_code == 303
    assert parse_qs(urlsplit(response.location).query)['target'] == ['collection:career']
    assert result_ids(soup(client, response.location)) == {ids['tag']}
    assert result_ids(soup(client, '/collections/career/?source=resources')) == {ids['tag']}


def test_folder_rules_require_selected_active_origin(career_library):
    _app, client, db, ids = career_library
    # A second origin must not import membership from a deselected bookmark folder.
    with db.write_transaction() as conn:
        CatalogSyncService(db)._upsert(conn, identity_key='folder', source_kind='resources', source_key='merged',
            item_type='web_page', title='Useful checklist', detail_uri='https://example.test/merged')
    assert result_ids(soup(client, career_url(source='resources'))) == {ids['tag']}
    assert ids['archived'] not in result_ids(soup(client, career_url()))
    assert result_ids(soup(client, career_url(archive='archived'))) == {ids['archived']}


def test_unknown_collection_and_unknown_modes_never_open_the_library(career_library):
    _app, client, _db, _ids = career_library
    for path in ('/collections/missing/', '/home/missing/', '/navigator/?target=collection:missing'):
        assert client.get(path).status_code == 404
    assert client.get('/api/catalog/items?target=collection:missing').json['items'] == []


def test_readable_resource_keeps_collection_search_and_return_url(career_library):
    _app, client, _db, _ids = career_library
    resource = client.post('/api/resources', json={
        'url': 'https://example.test/reading', 'title': 'Resume reading guide', 'enqueue': False,
    }).json['resource']
    page = soup(client, career_url(q='reading', sort='title', source='resources'))
    read = page.select_one('.gallery-card-actions a[href^="/resources/"]')
    assert read
    params = parse_qs(urlsplit(read['href']).query)
    back_params = parse_qs(urlsplit(params['return_to'][0]).query)
    assert back_params['target'] == ['collection:career']
    assert back_params['q'] == ['reading'] and back_params['sort'] == ['title']
    detail = soup(client, read['href'])
    back = detail.select_one('.reading-context > a')
    assert back and 'collection%3Acareer' in back['href']
    assert 'Resume reading guide' in detail.get_text()
    assert resource['id']


@pytest.mark.parametrize('width', [1280, 1440])
@pytest.mark.parametrize('ui', ['baseline', 'workbench'])
def test_career_desktop_journey_and_return_from_appended_batch(career_library, width, ui):
    from threading import Thread
    from werkzeug.serving import make_server
    playwright = pytest.importorskip('playwright.sync_api')
    app, client, db, _ids = career_library
    for index in range(16):
        response = client.post('/api/resources', json={
            'url': f'https://example.test/reading-{index:02d}',
            'title': f'Resume reading guide {index:02d}', 'enqueue': False,
        })
        assert response.status_code == 201
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f'http://127.0.0.1:{server.server_port}'
    errors = []
    review_dir = Path(os.environ['FLOWINONE_REVIEW_DIR']) if os.environ.get('FLOWINONE_REVIEW_DIR') else None
    if review_dir:
        review_dir.mkdir(parents=True, exist_ok=True)
    try:
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(channel='chrome', headless=True)
            page = browser.new_page(viewport={'width': width, 'height': 900})
            page.on('pageerror', lambda error: errors.append(str(error)))
            # All browser traffic is deterministic and offline, including original-site tabs.
            page.context.route('https://**/*', lambda route: route.fulfill(body='<h1>Original resource</h1>', content_type='text/html'))
            page.goto(base + '/?ui=' + ui, wait_until='networkidle')
            assert page.locator('.gallery-card').count() == 0
            if review_dir:
                page.screenshot(path=str(review_dir / f'home-{ui}-{width}.png'), full_page=True)
            with page.expect_navigation(wait_until='networkidle'):
                page.locator('#browse-mode').select_option('general')
            page.locator('[data-collection="career"]').click()
            assert page.locator('h1').inner_text() == '履歷與求職'
            assert page.locator('#navigator-q').get_attribute('placeholder') == '搜尋履歷與求職內的資源'
            assert page.get_by_label('集合內搜尋', exact=True).is_visible()
            assert page.locator('.app-nav #navigator-query').is_visible()
            assert page.locator('#navigator-q').bounding_box()['y'] < page.locator('h1').bounding_box()['y']
            assert page.locator('.browse-results').bounding_box()['x'] < 50
            # Use a small page size to exercise appended batches rather than a first-page-only return.
            current = urlsplit(page.url)
            pairs = [(key, value) for key, value in parse_qsl(current.query) if key not in {'limit', 'source'}]
            url = base + current.path + '?' + urlencode([*pairs, ('limit', '4'), ('source', 'resources')])
            page.goto(url, wait_until='networkidle')
            page.locator('#navigator-q').fill('reading')
            page.locator('#navigator-q').press('Enter')
            page.wait_for_load_state('networkidle')
            sort = page.get_by_role('combobox', name='結果排序', exact=True)
            sort.select_option('title')
            page.wait_for_url(lambda url: parse_qs(urlsplit(url).query).get('sort') == ['title'],
                              wait_until='networkidle')
            assert page.locator('#navigator-results-heading span').inner_text() == '17 個項目'
            chips = page.locator('.catalog-context')
            assert '已套用條件' in chips.inner_text() and '來源：新增網址' in chips.inner_text()
            assert chips.get_by_role('link', name='移除條件：搜尋：reading').is_visible()
            assert chips.get_by_role('link', name='移除條件：網頁／其他').is_visible()
            filter_menu = page.locator('.gallery-results-heading .navigator-advanced > summary')
            filter_menu.press('Enter')
            assert page.locator('.navigator-advanced[open] #navigator-tags').is_visible()
            panel = page.locator('.catalog-filter-panel').bounding_box()
            assert panel['x'] >= 0 and panel['x'] + panel['width'] <= width
            assert panel['y'] >= 0 and panel['y'] + panel['height'] <= 900
            if review_dir:
                page.screenshot(path=str(review_dir / f'filters-{ui}-{width}.png'))
            tags = page.locator('#navigator-tags')
            tags.fill('no-matches-for-paging')
            playwright.expect(page.locator('[data-navigator-item]')).to_have_count(0)
            playwright.expect(page.locator('[data-browse-next]')).to_have_count(0)
            tags.fill('')
            playwright.expect(page.locator('[data-navigator-item]')).to_have_count(4)
            playwright.expect(page.locator('[data-browse-next]')).to_be_visible()
            playwright.expect(tags).to_be_focused()
            page.keyboard.press('Escape')
            assert not page.locator('.navigator-advanced[open]').count()
            assert filter_menu.evaluate('(node) => node === document.activeElement')
            page.locator('#collection-heading').click()
            assert page.locator('[data-navigator-item]').count() == 4
            if review_dir:
                page.screenshot(path=str(review_dir / f'career-{ui}-{width}.png'), full_page=True)
            page.locator('[data-browse-next]').click()
            page.wait_for_function('document.querySelectorAll("[data-navigator-item]").length === 8')
            card = page.locator('[data-navigator-item]').nth(6)
            check_card_menu(page, card)
            title_link = card.locator('h3 a[data-gallery-detail-open]')
            title_link.scroll_into_view_if_needed()
            title_link.click()
            page.locator('[data-gallery-detail-content]:not([hidden])').wait_for()
            page.keyboard.press('Escape')
            assert title_link.evaluate('(node) => node === document.activeElement')
            assert not page.locator('[data-gallery-detail]').evaluate('(node) => node.open')
            original = card.locator('.gallery-original-link')
            with page.expect_popup() as popup:
                original.click()
            popup.value.wait_for_load_state()
            assert 'Original resource' in popup.value.content()
            popup.value.close()
            # Playwright clicks can scroll a control into view; record after that explicit action.
            read = card.locator('.gallery-card-actions > a', has_text='閱讀內容')
            read.scroll_into_view_if_needed()
            position = page.evaluate('window.scrollY')
            anchor = card.get_attribute('id')
            offset = card.evaluate('(node) => node.getBoundingClientRect().top')
            before_url = page.url
            read_return = parse_qs(urlsplit(read.get_attribute('href')).query)['return_to'][0]
            assert 'cursor' not in parse_qs(urlsplit(read_return).query)
            read.click()
            page.wait_for_load_state('networkidle')
            assert '/resources/' in page.url
            if review_dir:
                page.screenshot(path=str(review_dir / f'reading-{ui}-{width}.png'), full_page=True)
            page.get_by_role('link', name='返回履歷與求職', exact=True).click()
            page.wait_for_load_state('networkidle')
            page.wait_for_function('document.querySelectorAll("[data-navigator-item]").length === 8', timeout=10000)
            page.wait_for_timeout(200)
            before_params = parse_qs(urlsplit(before_url).query)
            after_params = parse_qs(urlsplit(page.url).query)
            for key in ('target', 'q', 'sort', 'limit', 'source', 'ui', 'media'):
                assert after_params.get(key) == before_params.get(key)
            assert page.locator('#navigator-q').input_value() == 'reading'
            assert sort.input_value() == 'title'
            assert page.locator('#navigator-results-heading span').inner_text() == '17 個項目'
            assert chips.get_by_role('link', name='移除條件：搜尋：reading').count() == 1
            assert chips.get_by_role('link', name='移除條件：網頁／其他').count() == 1
            assert abs(page.evaluate('window.scrollY') - position) <= 4
            assert abs(page.locator('#' + anchor).evaluate('(node) => node.getBoundingClientRect().top') - offset) <= 4
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            # A fresh submission of the same search must start at the top, not restore an old batch.
            page.locator('#navigator-q').press('Enter')
            page.wait_for_load_state('networkidle')
            assert page.locator('[data-navigator-item]').count() == 4
            assert page.evaluate('window.scrollY') < 100
            page.locator('[data-gallery-columns-option="1"]').click()
            assert page.locator('[data-navigator-item] h3').first.is_visible()
            assert page.locator('[data-navigator-item] .gallery-original-link').first.is_visible()
            if review_dir:
                page.screenshot(path=str(review_dir / f'career-list-{ui}-{width}.png'), full_page=True)
            page.locator('#navigator-q').fill('no-such-resource-987654')
            page.locator('#navigator-q').press('Enter')
            page.wait_for_url(lambda url: parse_qs(urlsplit(url).query).get('q') == ['no-such-resource-987654'],
                              wait_until='networkidle')
            assert page.locator('.gallery-empty').is_visible()
            assert 'Collection' in page.locator('.gallery-empty').inner_text()
            assert page.locator('#navigator-results-heading span').inner_text() == '0 個項目'
            if review_dir:
                page.screenshot(path=str(review_dir / f'empty-{ui}-{width}.png'), full_page=True)
            page.locator('.gallery-empty a', has_text='清除頁內篩選').click()
            page.wait_for_load_state('networkidle')
            reset_params = parse_qs(urlsplit(page.url).query)
            assert reset_params['target'] == ['collection:career']
            assert reset_params['source'] == ['resources']
            assert reset_params['sort'] == ['title']
            assert 'q' not in reset_params and 'media' not in reset_params
            assert page.locator('[data-navigator-item]').count() > 0
            assert not errors
            browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=3)


@pytest.mark.parametrize('ui,width', [('baseline',1280), ('baseline',1440), ('workbench',1280), ('workbench',1440)])
def test_home_keeps_maximum_length_collection_text_inside_cards(career_library, ui, width):
    from threading import Thread
    from werkzeug.serving import make_server
    from src.flowinone.catalog.smart_collections import SmartCollectionService, empty_rules
    playwright = pytest.importorskip('playwright.sync_api')
    app, _client, db, _ids = career_library
    entry = SmartCollectionService(db).save('L'*80, 'general', 'description'*36,
                                          {**empty_rules(), 'keywords':['resume']})
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(channel='chrome', headless=True)
            page = browser.new_page(viewport={'width':width,'height':900})
            page.goto(f'http://127.0.0.1:{server.server_port}/home/general/?ui={ui}', wait_until='networkidle')
            assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
            card = page.locator(f'[data-collection="{entry.key}"]')
            for selector in ['h3','p']:
                assert card.locator(selector).evaluate('(n)=>n.scrollWidth<=n.clientWidth')
            browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=3)
