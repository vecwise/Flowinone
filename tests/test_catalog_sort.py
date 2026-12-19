"""Applied source drafts and reversible Catalog ordering across desktop journeys."""

import os
from pathlib import Path
from threading import Thread
from urllib.parse import parse_qs, urlencode, urlsplit

from bs4 import BeautifulSoup
import pytest
from sqlalchemy import text
from werkzeug.serving import make_server

from run import create_app
from src.flowinone.catalog.browse import CatalogService
from src.flowinone.catalog.query import CATALOG_SORTS, CatalogQuery
from src.flowinone.catalog.sync import CatalogSyncService
from src.flowinone.resource_library.database import get_resource_database


@pytest.fixture
def sort_library(tmp_path, monkeypatch, automatic_eagle, automatic_local):
    monkeypatch.setattr('src.flowinone.web.common.compute_feature_flags', lambda: {
        'eagle': False, 'chrome': False, 'youtube': False, 'db': False,
    })
    monkeypatch.setattr('src.flowinone.catalog.blueprint.is_eagle_available', lambda: True)
    app = create_app({
        'TESTING': True, 'FLOWINONE_RESOURCE_DB_PATH': str(tmp_path / 'sort.db'),
        'FLOWINONE_CATALOG_SYNC_INLINE': False, 'FLOWINONE_RESOURCE_LINK_THUMBNAILS': False,
    })
    database = get_resource_database(tmp_path / 'sort.db', migrate=True)
    sync = CatalogSyncService(database)
    with database.write_transaction() as conn:
        for index, source in enumerate(('local', 'eagle', 'bookmarks', 'resources')):
            for number in (2, 10):
                key = f'{source}-{number}'
                item_id = sync._upsert(
                    conn, identity_key=key, source_kind=source, source_key=key,
                    item_type='web_page', title=f'Reference {number}',
                    detail_uri=f'https://example.test/{key}', original_url=f'https://example.test/{key}',
                    captured_at=f'2026-10-{number:02d}', tags=(('design', 'manual'),),
                )
                conn.execute(text(
                    'INSERT INTO item_user_state (catalog_item_id, favorite, open_count, last_viewed_at, updated_at) '
                    'VALUES (:id, :favorite, :count, :viewed, :viewed)'
                ), {'id': item_id, 'favorite': index % 2, 'count': index,
                    'viewed': f'2026-10-{index + 1:02d}'})
    return app, CatalogService(database)


@pytest.mark.parametrize('sort', CATALOG_SORTS)
def test_reverse_is_exact_inverse_including_ties_and_cursor_pages(sort_library, sort):
    _, service = sort_library
    values = {'q': 'Reference', 'sort': sort, 'seed': 17, 'limit': 100}
    forward = service.list(CatalogQuery.create(**values), include_facets=False)
    expected = [item['id'] for item in reversed(forward['items'])]
    assert len(expected) == 8
    query = CatalogQuery.create(**{**values, 'reverse': True, 'limit': 3})
    actual = []
    while True:
        result = service.list(query, include_facets=False)
        actual.extend(item['id'] for item in result['items'])
        if not result['next_cursor']:
            break
        query = CatalogQuery.create(**{**query.public_dict(), 'cursor': result['next_cursor']})
        assert len(actual) < 8
    assert actual == expected
    assert len(actual) == len(set(actual))


def test_reverse_signatures_api_saved_search_and_html_links(sort_library):
    app, service = sort_library
    forward = CatalogQuery.create(q='Reference', sort='title')
    backward = CatalogQuery.create(**{**forward.public_dict(), 'reverse': '1'})
    assert backward.signature() != forward.signature()
    assert backward.filter_signature() == forward.filter_signature()
    assert not CatalogQuery.create(reverse='0').reverse
    client = app.test_client()
    api = client.get('/api/catalog/items?q=Reference&sort=title&reverse=1&limit=2')
    assert api.status_code == 200
    assert api.get_json()['query']['reverse'] is True
    assert [item['id'] for item in api.get_json()['items']] == [
        item['id'] for item in reversed(service.list(forward)['items'])
    ][:2]
    saved = client.post('/api/catalog/saved-searches', json={'label': 'Reverse titles', 'query': backward.public_dict()})
    assert saved.status_code == 201
    soup = BeautifulSoup(client.get('/navigator/?q=Reference&sort=title&reverse=1&limit=2').data, 'html.parser')
    assert soup.select_one('[data-catalog-reverse]')['aria-pressed'] == 'true'
    assert soup.select_one('#navigator-query input[name=reverse]')['value'] == '1'
    assert parse_qs(urlsplit(soup.select_one('[data-browse-next]')['href']).query)['reverse'] == ['1']
    reopened = client.get(f"/navigator/views/{saved.get_json()['id']}/")
    assert parse_qs(urlsplit(reopened.location).query)['reverse'] == ['1']


@pytest.mark.parametrize('width', [1280, 1440])
@pytest.mark.parametrize('ui', ['baseline', 'workbench'])
def test_desktop_apply_sources_and_reverse_sort(sort_library, tmp_path, width, ui):
    playwright = pytest.importorskip('playwright.sync_api')
    app, _ = sort_library
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f'http://127.0.0.1:{server.server_port}'
    captures = Path(os.environ.get('FLOWINONE_REVIEW_DIR', tmp_path))
    captures.mkdir(parents=True, exist_ok=True)
    errors, source_posts = [], []
    try:
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(channel='chrome', headless=True)
            page = browser.new_page(viewport={'width': width, 'height': 900})
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.on('request', lambda request: source_posts.append(request.url)
                    if request.method == 'POST' and request.url.endswith('/browse-sources/') else None)
            page.goto(base + '/navigator/?' + urlencode({'q': 'Reference', 'sort': 'title', 'ui': ui}), wait_until='networkidle')
            initial_url = page.url
            item_ids = lambda: page.locator('[data-navigator-item]').evaluate_all('(items) => items.map(item => item.dataset.navigatorItem)')
            initial_ids = item_ids()
            assert len(initial_ids) == 8
            page.locator('.catalog-result-options > summary').click()
            page.locator('.navigator-advanced > summary').click()
            page.locator('.catalog-source-picker > summary').click()
            sources = page.locator('#global-source-form')
            sources.locator('input[value=eagle]').uncheck()
            sources.locator('input[value=resources]').focus()
            page.keyboard.press('Space')
            page.wait_for_timeout(350)
            assert source_posts == [] and page.url == initial_url and item_ids() == initial_ids
            page.screenshot(path=str(captures / f'source-draft-{ui}-{width}.png'), full_page=True)
            with page.expect_navigation(wait_until='networkidle'):
                sources.get_by_role('button', name='Apply／套用來源').click()
            assert len(source_posts) == 1
            assert len(item_ids()) == 4
            assert sources.locator('input:checked').evaluate_all('(inputs) => inputs.map(input => input.value)') == ['bookmarks', 'local']
            sources.get_by_role('button', name='全選', exact=True).click()
            page.wait_for_timeout(350)
            assert len(source_posts) == 1 and len(item_ids()) == 4
            with page.expect_navigation(wait_until='networkidle'):
                sources.get_by_role('button', name='Apply／套用來源').click()
            assert len(source_posts) == 2 and item_ids() == initial_ids
            more = page.locator('.catalog-result-options > summary')
            reverse = page.locator('[data-catalog-reverse]')
            if not reverse.is_visible():
                more.click()
            with page.expect_navigation(wait_until='networkidle'):
                reverse.click()
            assert item_ids() == list(reversed(initial_ids))
            assert reverse.get_attribute('aria-pressed') == 'true'
            page.screenshot(path=str(captures / f'reverse-sort-{ui}-{width}.png'), full_page=True)
            page.locator('#navigator-q').fill('Reference')
            with page.expect_navigation(wait_until='networkidle'):
                page.locator('#navigator-q').press('Enter')
            assert item_ids() == list(reversed(initial_ids))
            assert parse_qs(urlsplit(page.url).query)['reverse'] == ['1']
            more.press('Enter')
            reverse.focus()
            with page.expect_navigation(wait_until='networkidle'):
                page.keyboard.press('Enter')
            assert item_ids() == initial_ids
            assert reverse.get_attribute('aria-pressed') == 'false'
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            assert errors == []
            browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=5)


def test_reverse_button_and_apply_work_without_javascript(sort_library):
    playwright = pytest.importorskip('playwright.sync_api')
    app, _ = sort_library
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(channel='chrome', headless=True)
            page = browser.new_page(java_script_enabled=False, viewport={'width': 1280, 'height': 900})
            page.goto(f'http://127.0.0.1:{server.server_port}/navigator/?q=Reference&sort=title')
            more = page.locator('.catalog-result-options > summary')
            reverse = page.locator('[data-catalog-reverse]')
            more.click()
            with page.expect_navigation(wait_until='networkidle'):
                reverse.click()
            assert reverse.get_attribute('aria-pressed') == 'true'
            more.click()
            with page.expect_navigation(wait_until='networkidle'):
                reverse.click()
            assert reverse.get_attribute('aria-pressed') == 'false'
            page.locator('.catalog-result-options > summary').click()
            page.locator('.navigator-advanced > summary').click()
            page.locator('.catalog-source-picker > summary').click()
            sources = page.locator('#global-source-form')
            sources.locator('input[value=eagle]').uncheck()
            with page.expect_navigation(wait_until='networkidle'):
                sources.get_by_role('button', name='Apply／套用來源').click()
            assert page.locator('[data-navigator-item]').count() == 6
            browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=5)
