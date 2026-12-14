"""Image navigation freezes the exact browse scope and returns to its owning list."""

import json
import os
from pathlib import Path
from threading import Thread
from urllib.parse import parse_qs, urlencode, urlsplit

from bs4 import BeautifulSoup
from flask import send_file
from PIL import Image, ImageDraw
import pytest
from werkzeug.serving import make_server

from run import create_app
from src.flowinone.catalog.browse import CatalogService
from src.flowinone.catalog.query import CatalogQuery, CATALOG_SORTS
from src.flowinone.catalog.sync import CatalogSyncService
from src.flowinone.resource_library.database import get_resource_database


@pytest.fixture
def image_library(tmp_path, monkeypatch):
    monkeypatch.setattr('src.flowinone.web.common.compute_feature_flags', lambda: {
        'eagle': True, 'chrome': False, 'youtube': False, 'db': False})
    monkeypatch.setattr(CatalogService, '_eagle_allowed', lambda self: True)
    monkeypatch.setattr('src.flowinone.catalog.blueprint.is_eagle_available', lambda: True)
    monkeypatch.setattr('src.flowinone.catalog.presentation.resolve_bookmark_ids', lambda *args: [])
    app = create_app({'TESTING': True, 'FLOWINONE_CATALOG_SYNC_INLINE': False,
                      'FLOWINONE_RESOURCE_DB_PATH': str(tmp_path / 'viewer.db'),
                      'FLOWINONE_RESOURCE_LINK_THUMBNAILS': False})
    db = get_resource_database(tmp_path / 'viewer.db')
    sync, ids = CatalogSyncService(db), {}
    image_path = tmp_path / 'landscape.png'
    art = Image.new('RGB', (1600, 1000), '#e1ebe5')
    draw = ImageDraw.Draw(art)
    draw.ellipse((950, 120, 1130, 300), fill='#b27b45')
    draw.polygon([(0, 750), (500, 280), (1150, 1000), (0, 1000)], fill='#3c6354')
    draw.polygon([(550, 1000), (1120, 460), (1600, 820), (1600, 1000)], fill='#789783')
    art.save(image_path)
    app.add_url_rule('/test-landscape.png', 'test_landscape', lambda: send_file(image_path))
    with db.write_transaction() as conn:
        for index in range(15):
            key = f'page-{index:02d}'
            kind = 'video' if index == 14 else 'image'
            ids[key] = sync._upsert(conn, identity_key=key, source_kind='eagle', source_key=key,
                item_type=kind, title=f'Design landscape {index:02d}',
                detail_uri=f'/EAGLE_{kind}/{key}/', thumbnail_ref='/test-landscape.png',
                tags=(('landscape', 'source'),), captured_at=f'2026-10-{index + 1:02d}',
                metadata={'width': 1600, 'height': 1000})
        for key, source, title, tags in [('local', 'local', 'Design landscape local', ('landscape',)),
                 ('wrong-tag', 'eagle', 'Design outside', ('other',)),
                 ('wrong-title', 'eagle', 'Outside', ('landscape',))]:
            ids[key] = sync._upsert(conn, identity_key=key, source_kind=source, source_key=key,
                item_type='image', title=title, tags=tuple((tag, 'source') for tag in tags),
                detail_uri=f'/EAGLE_image/{key}/', thumbnail_ref='/test-landscape.png')

    def loader(key):
        return ({'name': f'Design landscape {key}', 'tags': ['landscape']},
                {'name': key, 'relative_path': key, 'source_url': '/test-landscape.png',
                 'thumbnail_route': '/test-landscape.png', 'mime_type': 'image/png'})
    monkeypatch.setattr('src.flowinone.web.eagle.get_eagle_image_details', loader)
    return app, db, ids


@pytest.mark.parametrize('sort', CATALOG_SORTS)
@pytest.mark.parametrize('reverse', [False, True])
def test_sequence_has_exact_filtered_paged_order(image_library, sort, reverse):
    app, db, ids = image_library
    service = CatalogService(db)
    query = CatalogQuery.create(q='Design', tags=['landscape'], sources=['eagle'], mode='non-h',
                                sort=sort, reverse=reverse, seed=17, limit=3)
    expected = []
    cursor = ''
    while True:
        from dataclasses import replace
        page = service.list(replace(query, cursor=cursor), include_facets=False)
        expected.extend(row['id'] for row in page['items'] if row['item_type'] == 'image')
        cursor = page['next_cursor']
        if not cursor:
            break
    assert service.image_sequence(query) == expected
    assert set(expected) == {ids[f'page-{index:02d}'] for index in range(14)}


def test_sequence_endpoint_source_cookie_and_reader_context(image_library):
    app, db, ids = image_library
    client = app.test_client()
    root = '/navigator/?q=Design&tags=landscape&source=eagle&sort=title&reverse=1&seed=19'
    page = BeautifulSoup(client.get('/EAGLE_image/page-02/', query_string={'return_to': root}).data, 'html.parser')
    assert page.select_one('.media-reading-actions .favorite-button')['data-favorite-url'] == f'/api/catalog/items/{ids["page-02"]}/events'
    context = json.loads(page.select_one('[data-image-viewer]')['data-image-viewer'])
    assert context['return_to'] == root
    response = client.get(context['sequence_url'])
    assert response.status_code == 200
    assert response.json['scope'] == context['scope']
    assert response.json['ids'][0] == ids['page-13']
    assert response.json['ids'][-1] == ids['page-00']
    client.set_cookie('flowinone_browse_sources', 'bookmarks')
    assert client.get(context['sequence_url']).json['ids'] == []
    for unsafe in ('https://example.test/navigator/', '//example.test/navigator/', '/api/catalog/items'):
        page = BeautifulSoup(client.get('/EAGLE_image/page-02/', query_string={'return_to': unsafe}).data, 'html.parser')
        context = json.loads(page.select_one('[data-image-viewer]')['data-image-viewer'])
        assert context['sequence_url'] == ''
        assert context['return_to'] == '/navigator/'


def test_sequence_respects_visibility_favorites_and_merged_source_priority(image_library):
    app, db, ids = image_library
    service = CatalogService(db)
    query = CatalogQuery.create(q='Design', tags=['landscape'], sources=['eagle'], mode='non-h', sort='title')
    service.record_event(ids['page-03'], 'hide')
    from sqlalchemy import text
    with db.write_transaction() as conn:
        conn.execute(text('UPDATE catalog_origins SET stale=1 WHERE catalog_item_id=:id'), {'id': ids['page-04']})
        conn.execute(text('UPDATE catalog_items SET is_deleted=1 WHERE id=:id'), {'id': ids['page-05']})
        CatalogSyncService(db)._upsert(conn, identity_key='page-02', source_kind='local', source_key='merged',
            item_type='image', title='Design landscape 02', detail_uri='/image/merged.jpg', tags=(('landscape', 'source'),))
    assert not set(service.image_sequence(query)) & {ids['page-03'], ids['page-04'], ids['page-05']}
    from dataclasses import replace
    assert ids['page-02'] in service.image_sequence(query)
    assert ids['page-02'] not in service.image_sequence(replace(query, sources=('local', 'eagle')))
    for key in ('page-07', 'page-09'):
        service.record_event(ids[key], 'favorite')
    assert service.image_sequence(replace(query, favorite=True)) == [ids['page-07'], ids['page-09']]


@pytest.mark.parametrize('reverse', [False, True])
def test_personalized_sequence_uses_the_same_secondary_order(image_library, reverse):
    app, db, ids = image_library
    from src.flowinone.catalog.preferences import PreferenceService
    PreferenceService(db).set_feedback(ids['page-02'], 'non-h', 'like')
    service = CatalogService(db)
    query = CatalogQuery.create(q='Design', tags=['landscape'], sources=['eagle'], mode='non-h',
                                sort='personalized', reverse=reverse, limit=48)
    expected = [row['id'] for row in service.list(query, include_facets=False)['items'] if row['item_type'] == 'image']
    assert service.image_sequence(query) == expected


@pytest.mark.parametrize('width', [1280, 1440])
@pytest.mark.parametrize('ui', ['baseline', 'curator', 'workbench'])
def test_zoom_arrows_and_escape_keep_appended_scope(image_library, width, ui):
    playwright = pytest.importorskip('playwright.sync_api')
    app, db, ids = image_library
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f'http://127.0.0.1:{server.server_port}'
    capture = Path(os.environ['FLOWINONE_REVIEW_DIR']) if os.environ.get('FLOWINONE_REVIEW_DIR') else None
    try:
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(channel='chrome', headless=True)
            page = browser.new_page(viewport={'width': width, 'height': 900})
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            root = f'/navigator/?q=Design&tags=landscape&source=eagle&sort=title&unviewed=1&limit=4&ui={ui}'
            page.goto(base + root, wait_until='networkidle')
            page.locator('[data-browse-next]').click()
            page.wait_for_function('document.querySelectorAll("[data-navigator-item]").length === 8')
            card = page.locator(f'[data-navigator-item="{ids["page-06"]}"] .gallery-card-media')
            card.scroll_into_view_if_needed()
            before = page.evaluate('scrollY')
            card.click()
            playwright.expect(page.locator('[data-image-position]')).to_have_text('第 7 / 14 張')
            page.wait_for_function('document.querySelector("[data-viewer-image]").naturalWidth === 1600')
            page.get_by_role('button', name='放大', exact=True).click()
            assert page.locator('[data-image-stage]').evaluate('(el) => el.scrollWidth > el.clientWidth')
            stage = page.locator('[data-image-stage]')
            box = stage.bounding_box()
            original_left = stage.evaluate('(el) => el.scrollLeft')
            page.mouse.move(box['x'] + 300, box['y'] + 250)
            page.mouse.down()
            page.mouse.move(box['x'] + 220, box['y'] + 200, steps=4)
            page.mouse.up()
            assert stage.evaluate('(el) => el.scrollLeft') > original_left
            page.get_by_role('button', name='150% · 重設', exact=True).click()
            assert not page.locator('.is-zoomed').count()
            page.locator('[data-viewer-image]').click()
            assert page.locator('.is-zoomed').count() == 1
            page.locator('[data-viewer-image]').click()
            assert not page.locator('.is-zoomed').count()
            page.keyboard.press('+')
            assert page.locator('.is-zoomed').count() == 1
            if capture:
                capture.mkdir(parents=True, exist_ok=True)
                page.screenshot(path=str(capture / f'zoom-{ui}-{width}.png'))
            page.keyboard.press('0')
            page.keyboard.press('ArrowRight')
            page.wait_for_url('**/EAGLE_image/page-07/**', wait_until='domcontentloaded')
            playwright.expect(page.locator('[data-image-position]')).to_have_text('第 8 / 14 張')
            back = parse_qs(urlsplit(page.url).query)['return_to'][0]
            assert parse_qs(urlsplit(back).query)['unviewed'] == ['1']
            assert parse_qs(urlsplit(back).query)['source'] == ['eagle']
            page.keyboard.press('ArrowLeft')
            page.wait_for_url('**/EAGLE_image/page-06/**', wait_until='domcontentloaded')
            playwright.expect(page.locator('[data-image-position]')).to_have_text('第 7 / 14 張')
            search = page.locator('#globalSearch')
            search.fill('Draft')
            current_url = page.url
            search.press('ArrowRight')
            assert page.url == current_url
            page.locator('[data-image-fit]').focus()
            if capture:
                page.screenshot(path=str(capture / f'viewer-{ui}-{width}.png'))
            page.keyboard.press('Escape')
            page.wait_for_url('**/navigator/**', wait_until='networkidle')
            assert page.locator('#navigator-q').input_value() == 'Design'
            assert page.locator('[data-source-shortcut][value=eagle]').get_attribute('aria-pressed') == 'true'
            # Two viewed items leave the unviewed set; the remaining batch chain still restores.
            page.wait_for_function('document.querySelectorAll("[data-navigator-item]").length >= 8')
            page.wait_for_function('(old) => Math.abs(scrollY - old) < 100', arg=before)
            assert not page.evaluate('document.documentElement.scrollWidth > innerWidth')
            assert not errors
            if ui == 'baseline' and width == 1280:
                for key, disabled in [('page-00', 'previous'), ('page-13', 'next')]:
                    page.goto(base + f'/EAGLE_image/{key}/?' + urlencode({'return_to': root}), wait_until='domcontentloaded')
                    playwright.expect(page.locator('[data-image-position]')).to_contain_text(' / ')
                    playwright.expect(page.locator(f'[data-image-{disabled}]')).to_be_disabled()
                    url = page.url
                    page.keyboard.press('ArrowLeft' if disabled == 'previous' else 'ArrowRight')
                    assert page.url == url
            browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()
