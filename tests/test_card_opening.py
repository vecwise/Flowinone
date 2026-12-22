"""Cards lead to the original website or media reader; preview remains optional."""

import os
import shutil
import subprocess
from pathlib import Path
from threading import Thread
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup
from flask import send_file
import pytest
from werkzeug.serving import make_server

from run import create_app
from src.flowinone.catalog.browse import CatalogService
from src.flowinone.catalog.sync import CatalogSyncService
from src.flowinone.resource_library.database import get_resource_database


@pytest.fixture
def viewing_library(tmp_path, monkeypatch, automatic_eagle, automatic_local):
    monkeypatch.setattr('src.flowinone.web.common.compute_feature_flags', lambda: {
        'eagle': True, 'chrome': False, 'youtube': False, 'db': False})
    monkeypatch.setattr(CatalogService, '_eagle_allowed', lambda self: True)
    monkeypatch.setattr('src.flowinone.catalog.blueprint.is_eagle_available', lambda: True)
    monkeypatch.setattr('src.flowinone.catalog.presentation.resolve_bookmark_ids', lambda *args: [])
    app = create_app({'TESTING': True, 'FLOWINONE_CATALOG_SYNC_INLINE': False,
                      'FLOWINONE_RESOURCE_DB_PATH': str(tmp_path / 'viewing.db'),
                      'FLOWINONE_RESOURCE_LINK_THUMBNAILS': False})
    db = get_resource_database(tmp_path / 'viewing.db')
    sync, ids = CatalogSyncService(db), {}
    with db.write_transaction() as conn:
        for source in ('bookmarks', 'eagle', 'local'):
            for index in range(12):
                key = f'{source}-{index:02d}'
                kind = 'video' if source == 'eagle' and index == 0 else 'image'
                url = f'https://example.test/{key}'
                ids[key] = sync._upsert(conn, identity_key=key, source_kind=source, source_key=key,
                    item_type='web_page' if source == 'bookmarks' else kind,
                    source_path=f"{key}.jpg" if source == "local" else None,
                    title=f'Design {key}', original_url=url if source == 'bookmarks' else '',
                    detail_uri=url if source == 'bookmarks' else
                        f'/EAGLE_{kind}/{key}/' if source == 'eagle' else f'/image/{key}.jpg',
                    thumbnail_ref='/static/collection_general.svg',
                    tags=(('design', 'source'),), metadata={'folder_path': 'Design'} if source == 'bookmarks' else {})

    def loader(key, *_):
        return ({'name': f'Design {key}', 'tags': ['design']},
                {'name': f'Design {key}', 'relative_path': key,
                 'source_url': '/test-clip.mp4' if key == 'eagle-00' else '/static/collection_general.svg',
                 'thumbnail_route': '/static/collection_general.svg', 'mime_type': 'video/mp4'})
    monkeypatch.setattr('src.flowinone.web.eagle.get_eagle_image_details', loader)
    monkeypatch.setattr('src.flowinone.web.media.get_image_details', loader)
    monkeypatch.setattr('src.flowinone.web.eagle.get_eagle_video_details', loader)
    monkeypatch.setattr('src.flowinone.catalog.api.get_eagle_video_details',
                        lambda key: ({}, SimpleNamespace(source_url=loader(key)[1]['source_url'])))
    return app, ids


@pytest.mark.parametrize('selected', ['bookmarks', 'eagle', 'all'])
def test_direct_links_and_optional_preview_keep_the_source_contract(viewing_library, selected):
    app, ids = viewing_library
    client = app.test_client()
    root = '/navigator/?q=Design&tags=design&sort=title&limit=48&view=grid'
    if selected != 'all':
        root += f'&source={selected}'
    soup = BeautifulSoup(client.get(root, follow_redirects=True).data, 'html.parser')
    for card in soup.select('[data-navigator-item]'):
        source = card['data-card-source']
        cover = card.select_one('.gallery-card-media')
        title = card.select_one('h3 a')
        for link in (cover, title):
            if source in ('bookmarks', 'eagle', 'local'):
                assert not link.has_attr('data-gallery-detail-open')
                assert card.select_one('button[data-gallery-detail-open]')
            if source == 'bookmarks':
                assert link['target'] == '_blank'
                assert link['href'].startswith('https://example.test/bookmarks-')
            elif source == 'eagle':
                is_video = card['data-media-category'] == 'video'
                assert link['href'].startswith('/watch/' if is_video else '/view/')
                assert link.get('target') != '_blank'
                back = parse_qs(urlsplit(link['href']).query)['return_to'][0]
                assert parse_qs(urlsplit(back).query)['q'] == ['Design']
                reader = BeautifulSoup(client.get(link['href']).data, 'html.parser')
                assert reader.select_one('.media-reading-stage img, .media-reading-stage video')
                back_selector = '.video-watch-back' if is_video else '.detail-reading-nav a'
                assert reader.select_one(back_selector)['href'] == back
            else:
                assert link['href'].startswith('/view/')
                reader = BeautifulSoup(client.get(link['href']).data, 'html.parser')
                assert reader.select_one('[data-image-stage] [data-viewer-image]')
    management = soup.select_one('[data-gallery-detail-management]')
    assert not management.has_attr('open')
    assert management.select_one('[data-gallery-classification-edit]')


@pytest.mark.parametrize('width,view', [(1280, 'grid'), (1440, 'masonry')])
def test_bookmark_search_uses_intrinsic_cover_ratios(viewing_library, width, view):
    playwright = pytest.importorskip('playwright.sync_api')
    app, _ = viewing_library
    database = get_resource_database(Path(app.config['FLOWINONE_RESOURCE_DB_PATH']))
    sync = CatalogSyncService(database)
    covers = [('web_page', (100, 170)), ('web_page', (160, 100)), ('album', (125, 200)),
              ('video', (100, 160)), ('web_page', None)]
    with database.write_transaction() as conn:
        ids = [sync._upsert(conn, identity_key=f'cover:{index}', source_kind='bookmarks', source_key=f'cover:{index}',
                           item_type=kind, title=f'Cover search {index}', original_url=f'https://example.test/cover-{index}',
                           thumbnail_ref=f'/test-cover/{size[0]}/{size[1]}.svg' if size else None)
               for index, (kind, size) in enumerate(covers)]

    @app.get('/test-cover/<int:width>/<int:height>.svg')
    def cover_image(width, height):
        return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}"/>',
                200, {'Content-Type': 'image/svg+xml'})

    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(channel='chrome', headless=True)
            page = browser.new_page(viewport={'width': width, 'height': 900})
            page.goto(f'http://127.0.0.1:{server.server_port}/navigator/?source=bookmarks&q=Cover+search&view={view}')
            frames = [page.locator(f'#item-{item_id} > .gallery-card-media') for item_id in ids]
            for frame, (_, size) in zip(frames, covers):
                if size:
                    frame.scroll_into_view_if_needed()
                    playwright.expect(frame.locator('img')).to_have_js_property('naturalWidth', size[0])

            def ratio(frame):
                box = frame.bounding_box()
                return box['width'] / box['height']

            for frame, (_, (image_width, image_height)) in zip(frames[:3], covers[:3]):
                assert ratio(frame) == pytest.approx(image_width / image_height, abs=0.005)
            assert ratio(frames[3]) == pytest.approx(16 / 9, abs=0.005)
            assert ratio(frames[4]) == pytest.approx(16 / 10, abs=0.005)
            playwright.expect(frames[4]).to_contain_text('暫無預覽圖片')

            page.locator('.catalog-result-options > summary').click()
            shape = page.locator('#browse-shape')
            playwright.expect(page.locator('[data-gallery-shape-hint]')).to_contain_text('瀑布流依封面原比例')
            for option, expected in [('landscape', 16 / 9), ('portrait', 3 / 4), ('square', 1)]:
                shape.select_option(option)
                assert ratio(frames[0]) == pytest.approx(expected, abs=0.005)
            shape.select_option('auto')
            assert ratio(frames[0]) == pytest.approx(100 / 170, abs=0.005)
            browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=3)


@pytest.mark.parametrize('width', [1280, 1440])
@pytest.mark.parametrize('ui', ['baseline', 'curator', 'workbench'])
def test_desktop_direct_open_preview_and_appended_return(viewing_library, width, ui):
    playwright = pytest.importorskip('playwright.sync_api')
    app, ids = viewing_library
    ffmpeg = shutil.which('ffmpeg')
    if not ffmpeg:
        pytest.skip('ffmpeg is needed to verify video playback')
    clip = Path(app.config['FLOWINONE_RESOURCE_DB_PATH']).with_suffix('.mp4')
    subprocess.run([ffmpeg, '-y', '-loglevel', 'error', '-f', 'lavfi', '-i',
                    'color=c=0x436b59:s=320x180:d=1', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', str(clip)], check=True)
    app.add_url_rule('/test-clip.mp4', 'test_clip', lambda: send_file(clip, conditional=True))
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
            page.context.route('https://**/*', lambda route: route.fulfill(body='<h1>Original website</h1>', content_type='text/html'))
            page.goto(base + f'/navigator/?source=bookmarks&q=Design&tags=design&sort=title&limit=4&ui={ui}', wait_until='networkidle')
            first = page.locator('[data-navigator-item]').first
            quick_preview = first.locator('button[data-gallery-detail-open]')
            metadata = first.locator('.album-card-meta')
            playwright.expect(metadata).to_contain_text('書籤')
            assert first.locator('h3').bounding_box()['y'] < metadata.bounding_box()['y']
            page.mouse.move(0, 0)
            playwright.expect(quick_preview).to_have_css('opacity', '0')
            first.hover()
            playwright.expect(quick_preview).to_have_css('opacity', '1')
            favorite = first.locator('.navigator-favorite')
            favorite.click()
            playwright.expect(favorite).to_have_attribute('aria-pressed', 'true')
            page.locator('#navigator-q').focus()
            page.mouse.move(0, 0)
            playwright.expect(favorite).to_have_css('opacity', '1')
            playwright.expect(quick_preview).to_have_css('opacity', '0')
            first.locator('.gallery-card-media').focus()
            playwright.expect(quick_preview).to_have_css('opacity', '1')
            if capture:
                capture.mkdir(parents=True, exist_ok=True)
                page.locator('#navigator-q').focus()
                page.mouse.move(0, 0)
                playwright.expect(quick_preview).to_have_css('opacity', '0')
                page.screenshot(path=str(capture / f'cards-bookmarks-{ui}-{width}.png'))
            page.locator('[data-browse-next]').click()
            page.wait_for_function('document.querySelectorAll("[data-navigator-item]").length === 8')
            card = page.locator('[data-navigator-item]').nth(6)
            link = card.locator('.gallery-card-media')
            for target in (link, card.locator('h3 a')):
                target.scroll_into_view_if_needed()
                before = page.evaluate('scrollY')
                with page.expect_popup() as popup:
                    target.click()
                popup.value.wait_for_load_state()
                assert popup.value.url.startswith('https://example.test/bookmarks-')
                popup.value.close()
                assert not page.locator('[data-gallery-detail]').evaluate('(el) => el.open')
                assert abs(page.evaluate('scrollY') - before) < 20
            preview = card.locator('button[data-gallery-detail-open]')
            preview.click()
            page.locator('[data-gallery-detail-content]:not([hidden])').wait_for()
            assert not page.locator('[data-gallery-classification-edit]').is_visible()
            assert not page.locator('[data-gallery-detail-description]').is_visible()
            page.locator('[data-gallery-detail-management] > summary').click()
            assert page.locator('[data-gallery-classification-edit]').is_visible()
            page.locator('.navigator-detail-related-item').first.click()
            page.wait_for_function('!document.querySelector("[data-gallery-detail-management]").open')
            page.keyboard.press('Escape')
            assert preview.evaluate('(el) => el === document.activeElement')
            page.locator('.channel-source-filter > summary').click()
            page.locator('[data-source-shortcut][value=eagle]').click()
            playwright.expect(page.locator('[data-source-shortcut][value=eagle]')).to_have_attribute('aria-pressed', 'true')
            assert page.locator('#navigator-q').input_value() == 'Design'
            assert {card for card in page.locator('[data-card-source]').evaluate_all('(els) => els.map(el => el.dataset.cardSource)')} == {'eagle'}
            if capture:
                page.mouse.move(0, 0)
                page.screenshot(path=str(capture / f'cards-eagle-{ui}-{width}.png'))
            # First item is a video and goes straight to its player.
            page.locator('[data-navigator-item] h3 a').first.click()
            page.wait_for_load_state('networkidle')
            assert '/watch/' in page.url
            assert page.get_by_role('group', name='影片播放器').get_by_role('button', name='播放', exact=True).is_visible()
            assert not page.locator('video[autoplay]').count()
            page.locator('.media-reading-stage video').evaluate('(video) => video.play()')
            page.wait_for_function('document.querySelector("video").currentTime > 0')
            page.locator('.video-watch-back').click()
            page.wait_for_url('**/navigator/**', wait_until='domcontentloaded')
            playwright.expect(page.locator('[data-navigator-item]')).to_have_count(4)
            playwright.expect(page.locator('#navigator-q')).to_have_value('Design')
            page.locator('[data-browse-next]').click()
            page.wait_for_function('document.querySelectorAll("[data-navigator-item]").length === 8')
            image = page.locator('[data-navigator-item]').nth(6).locator('.gallery-card-media')
            image.scroll_into_view_if_needed()
            before = page.evaluate('scrollY')
            image.click()
            playwright.expect(page.locator('[data-image-position]')).to_contain_text(' / ')
            assert '/view/' in page.url
            assert page.locator('.media-reading-stage img').is_visible()
            related = page.locator('[data-related-item]')
            assert related.count() > 0
            assert all(urlsplit(href).path.startswith(('/view/', '/watch/')) for href in related.evaluate_all('(els) => els.map(el => el.href)'))
            if capture:
                capture.mkdir(parents=True, exist_ok=True)
                page.screenshot(path=str(capture / f'viewing-{ui}-{width}.png'))
            page.locator('.detail-reading-nav a').first.click()
            page.wait_for_load_state('networkidle')
            page.wait_for_function('document.querySelectorAll("[data-navigator-item]").length >= 8')
            page.wait_for_function('(old) => Math.abs(scrollY - old) < 30', arg=before)
            assert page.locator('[data-source-shortcut][value=eagle]').get_attribute('aria-pressed') == 'true'
            assert page.locator('#navigator-q').input_value() == 'Design'
            assert not page.evaluate('document.documentElement.scrollWidth > innerWidth')
            assert not errors
            browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


@pytest.mark.parametrize('width', [1280, 1440])
def test_desktop_eagle_related_readers_restore_results(viewing_library, width):
    from playwright.sync_api import expect, sync_playwright

    app, ids = viewing_library
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(channel='chrome', headless=True)
            page = browser.new_page(viewport={'width': width, 'height': 900})
            base = f'http://127.0.0.1:{server.server_port}'
            # Force overflow on every visit even with this small synthetic library.
            page.add_init_script('''document.addEventListener('DOMContentLoaded', () => {
                const style = document.createElement('style');
                style.textContent = '.explore-body {max-height: 180px !important}';
                document.head.append(style);
            })''')
            page.goto(base + '/navigator/?q=Design&source=eagle&sort=title')
            card = page.locator(f'#item-{ids["eagle-09"]}')
            card.hover()
            card.locator('.gallery-card-more summary').click()
            card.get_by_text('找相似作品').click()
            dialog = page.locator('.explore-dialog')
            images = dialog.locator('a[href*="/view/"]')
            video = dialog.locator('a[href*="/watch/"]').first
            expect(video).to_be_visible()
            expect(images.first).to_be_visible()
            images.last.scroll_into_view_if_needed()
            body = dialog.locator('.explore-body')
            top = body.evaluate('node => node.scrollTop')
            assert top > 0
            outer = page.evaluate('scrollY')
            titles = images.all_text_contents()
            images.last.click()
            expect(page.locator('[data-image-viewer]')).to_be_visible()
            page.locator('.detail-reading-nav a').first.click()
            expect(images.first).to_be_visible()
            assert images.all_text_contents() == titles
            expect(body).to_have_js_property('scrollTop', top)
            page.wait_for_function('y => Math.abs(scrollY - y) < 30', arg=outer, timeout=5000)
            video.click()
            expect(page.locator('.video-watch-stage video')).to_be_visible()
            page.go_back()
            expect(video).to_be_visible()
            page.keyboard.press('Escape')
            expect(dialog).to_have_count(0)
            browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()
