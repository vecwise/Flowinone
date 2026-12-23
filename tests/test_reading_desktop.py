"""Desktop album continuation and real HTML video seek/pause persistence."""
from dataclasses import replace
import os
from pathlib import Path
import re
import subprocess
from time import monotonic
from threading import Thread
from types import SimpleNamespace
from urllib.parse import parse_qs, parse_qsl, urlencode, urlsplit
from PIL import Image
import pytest
from card_menu_checks import check_card_menu
from sqlalchemy import text
from werkzeug.serving import make_server
from playwright.sync_api import sync_playwright,expect
from src.file_handler.paths import _build_thumbnail_route
from src.flowinone.catalog.albums import album_source_key
from src.flowinone.catalog.browse import CatalogService
from src.flowinone.catalog.classification import ClassificationService
from src.flowinone.catalog.query_params import query_pairs
from src.flowinone.resource_library.worker import ResourceWorker
from test_eagle_albums import albums
from test_reading_progress import book_data


@pytest.mark.parametrize(('width', 'ui'), [(1280, 'workbench'), (1440, 'baseline')])
def test_single_page_reader_saves_loaded_pages_and_returns_to_appended_cover(albums, width, ui):
    app, _, db, reading, _, book, pages = book_data(albums)
    sync = albums[3]
    with db.write_transaction() as conn:
        for index in range(29):
            key = f'fixture-book-{index:02}'
            sync._upsert(conn, identity_key=key, source_kind='local', source_key=key,
                         item_type='album', title=f'Fixture book {index:02}',
                         thumbnail_ref='/static/default_thumbnail.svg')
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f'http://127.0.0.1:{server.server_port}'
    second = pages[1]['id']
    fail_second_once = True

    def original(route):
        nonlocal fail_second_once
        item = urlsplit(route.request.url).path.split('/')[-2]
        if item == second and fail_second_once:
            fail_second_once = False
            route.fulfill(status=503, body='temporarily unavailable')
            return
        w, h = (800, 1200) if item == second else (1440, 960)
        route.fulfill(content_type='image/svg+xml', body=(
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}">'
            '<rect width="100%" height="100%" fill="teal"/></svg>'))

    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel='chrome', headless=True)
            page = browser.new_page(viewport={'width': width, 'height': 900})
            page.route('**/catalog/items/*/image?*', original)
            page.goto(f'{base}/navigator/?channel=album&source=eagle&source=local&sort=title&limit=12&ui={ui}')
            grid = page.locator('.album-browse .gallery-grid')
            cover = grid.locator(f'#item-{book} .gallery-card-media')
            expect(cover).to_have_count(0)
            load_more = page.locator('[data-browse-next]')
            load_more.click()
            expect(grid.locator('.gallery-card')).to_have_count(24)
            load_more.click()
            expect(cover).to_be_visible()
            cover.scroll_into_view_if_needed()
            position = cover.bounding_box()['y']
            cover.press('Enter')

            wall = page.locator('.media-gallery .gallery-grid')
            expect(wall).to_have_attribute('data-gallery-columns', '4')
            for count in (4, 5, 4):
                choice = page.locator(f'[data-gallery-columns-option="{count}"]')
                if count == 5:
                    choice.click()
                    page.reload()
                else:
                    choice.press('Enter')
                expect(wall).to_have_attribute('data-gallery-columns', str(count))
                bounds = wall.bounding_box()
                assert bounds['width'] == pytest.approx(min(width * .9, 1280), abs=1)
                assert bounds['x'] * 2 + bounds['width'] == pytest.approx(width, abs=1)
                first, following = [wall.locator('.gallery-card-media').nth(i).bounding_box() for i in range(2)]
                assert first['width'] == pytest.approx((bounds['width'] - (count - 1) * 8) / count, abs=1)
                assert following['x'] - first['x'] - first['width'] == pytest.approx(8, abs=1)
                expect(wall.locator('.gallery-card-media').first).to_be_in_viewport()
            expect(wall.locator('.gallery-card-media').first).to_have_attribute('data-album-thumb-page', '1')
            assert not reading.get(book)
            wall.locator('.gallery-card-media').first.click()
            stage = page.locator('[data-single-album-reader]')
            image = stage.locator('img')
            counter = stage.locator('[data-album-page-counter]')
            status = stage.locator('[data-album-page-status]')
            expect(counter).to_have_text('第 1／100 頁')
            expect(status).to_have_text('進度已保存')
            original = image.bounding_box()
            page.locator('#sidebar-toggle').click()
            expect(page.locator('#sidebar-shade')).to_be_visible()
            assert image.bounding_box() == original
            page.keyboard.press('Escape')
            expect(page.locator('#app-sidebar')).to_be_hidden()
            expect(counter).to_have_text('第 1／100 頁')
            expect(stage.get_by_role('button', name='上一頁')).to_have_attribute('aria-disabled', 'true')
            stage.get_by_role('button', name='下一頁').click()
            retry = stage.get_by_role('button', name='重試載入')
            expect(retry).to_be_visible()
            expect(counter).to_have_text('第 1／100 頁')
            assert reading.get(book)['position'] == 1
            retry.press('Enter')
            expect(counter).to_have_text('第 2／100 頁')
            expect(status).to_have_text('進度已保存')
            bounds = image.bounding_box()
            assert bounds['width'] / bounds['height'] == pytest.approx(2 / 3, abs=.01)
            assert reading.get(book)['position'] == 2
            menu = stage.locator('[data-reader-menu]')
            trigger = menu.locator('summary')
            expect(trigger).to_be_in_viewport()
            rect = trigger.bounding_box()
            assert bounds['x'] <= rect['x'] <= bounds['x'] + bounds['width'] - rect['width']
            trigger.click()
            expect(menu.locator('[data-card-related] svg')).to_have_css('width', '17px')
            menu.get_by_role('button', name='設為圖集封面').click()
            expect(menu.get_by_role('button', name='目前封面')).to_be_disabled()
            expect(counter).to_have_text('第 2／100 頁')
            assert reading.get(book)['position'] == 2

            page.reload()
            expect(counter).to_have_text('第 2／100 頁')
            trigger.press('Enter')
            expect(menu.get_by_role('button', name='目前封面')).to_be_disabled()
            page.keyboard.press('ArrowRight')
            expect(counter).to_have_text('第 3／100 頁')
            trigger.click()
            expect(menu.get_by_role('button', name='設為圖集封面')).to_be_enabled()
            page.keyboard.press('Escape')
            expect(status).to_have_text('進度已保存')
            stage.get_by_role('button', name='縮圖總覽').press('Enter')
            overview = page.get_by_role('dialog', name='縮圖總覽')
            expect(overview.locator('[aria-current=page]')).to_be_focused()
            overview.locator(f'#item-{second} .gallery-card-media').click()
            expect(overview).to_be_hidden()
            expect(counter).to_have_text('第 2／100 頁')
            stage.get_by_role('link', name='← 返回列表').press('Enter')
            expect(cover).to_be_focused()
            assert urlsplit(page.url).fragment == f'item-{book}'
            assert parse_qs(urlsplit(page.url).query)['sort'] == ['title']
            assert cover.bounding_box()['y'] == pytest.approx(position, abs=5)
            assert reading.get(book)['position'] == 2
            page.locator(f'#item-{book} .reading-resume-link').click()
            expect(counter).to_have_text('第 2／100 頁')
            expect(image).to_be_in_viewport(ratio=1)
            browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=3)


@pytest.mark.parametrize(('width', 'ui'), [(1280, 'baseline'), (1440, 'workbench')])
def test_eagle_folder_and_album_share_media_controls(albums, tmp_path, monkeypatch, width, ui):
    app, _, _, sync, _, _, _, items, *_ = albums
    keys = ['page-1', 'video', 'page-2']
    by_key = {item['id']: item for item in items}
    items[:] = [by_key[key] for key in keys]
    assert sync.sync(['eagle'])['eagle']['status'] == 'complete'
    _, _, _, reading, _, book, _ = book_data(albums)
    video_id = reading.for_origin('eagle', 'video')
    records = [{**item, 'thumbnail_route': f"/serve_image/{str(tmp_path / (item['id'] + '.jpg')).lstrip('/')}"}
               for item in items]

    def folder(_folder_id, offset, limit):
        return {'name': 'Eagle 測試資料夾', 'category': 'folder', 'pagination': {
            'limit': limit, 'total': len(records), 'previous_offset': None,
            'next_offset': offset + limit if offset + limit < len(records) else None,
        }}, [dict(item) for item in records[offset:offset + limit]]

    for key, color in zip(keys, ('teal', 'steelblue', 'peru'), strict=True):
        Image.new('RGB', (640, 420), color).save(tmp_path / f'{key}.jpg')
    clip = tmp_path / 'clip.mp4'
    subprocess.run(['ffmpeg', '-loglevel', 'error', '-f', 'lavfi', '-i', 'color=c=steelblue:s=160x90:r=10',
                    '-t', '2', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', str(clip)], check=True)
    app.config['FLOWINONE_MEDIA_ROOTS'] = [str(tmp_path)]

    def image_details(key):
        return {}, SimpleNamespace(source_url=f'/serve_image/{str(tmp_path / (key + ".jpg")).lstrip("/")}')

    def video_details(_key):
        return {}, SimpleNamespace(source_url=f'/serve_video/{str(clip).lstrip("/")}')

    monkeypatch.setattr('src.flowinone.web.eagle.get_eagle_images_by_folderid', folder)
    monkeypatch.setattr('src.flowinone.web.eagle.get_subfolders_info', lambda _: [])
    for module in ('src.flowinone.web.media', 'src.flowinone.catalog.api'):
        monkeypatch.setattr(f'{module}.get_eagle_image_details', image_details)
        monkeypatch.setattr(f'{module}.get_eagle_video_details', video_details)

    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f'http://127.0.0.1:{server.server_port}'
    review = os.environ.get('FLOWINONE_REVIEW_DIR')
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel='chrome', headless=True)
            page = browser.new_page(viewport={'width': width, 'height': 900})
            page.context.add_cookies([{'name': 'flowinone_browse_mode', 'value': 'nsfw', 'url': base}])
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            for label, path, limit in [('folder', '/EAGLE_folder/work/', 1), ('album', f'/albums/{book}/', 3)]:
                assert page.goto(f'{base}{path}?source=eagle&mode=general&ui={ui}&limit={limit}').ok
                gallery = page.locator('.media-gallery [data-gallery-view]')
                covers = gallery.locator('.gallery-card-media[data-gallery-image]')
                columns = page.locator('[data-gallery-columns-option="5"]')
                if label == 'folder':
                    columns.click()
                expect(columns).to_have_attribute('aria-pressed', 'true')
                if label == 'album':
                    # Explicit grid links retain the zoomable gallery viewer.
                    page.goto(page.url + '&view=grid')
                    expect(columns).to_have_attribute('aria-pressed', 'true')
                covers.first.click()
                viewer = page.get_by_role('dialog', name='圖片檢視器')
                expect(viewer.get_by_role('img', name='1.jpg')).to_be_visible()
                viewer.get_by_role('button', name='放大', exact=True).click()
                expect(viewer.locator('[data-image-fit]')).to_have_text('150% · 重設')
                if review:
                    page.screenshot(path=str(Path(review) / f'{label}-viewer-{width}.png'))
                page.keyboard.press('ArrowRight')
                expect(viewer.get_by_role('img', name='2.jpg')).to_be_visible()
                expect(viewer.get_by_role('button', name='下一張')).to_be_disabled()
                page.keyboard.press('Escape')
                expect(covers.last).to_be_focused()
                assert urlsplit(page.url).path == path
                if label == 'folder':
                    expect(gallery.locator('.gallery-card')).to_have_count(3)
                    expect(page.locator('[data-gallery-loaded-count]')).to_have_text('3')
                video_cover = gallery.locator('[data-card-type="video"] .gallery-card-media')
                video_url = urlsplit(video_cover.get_attribute('href'))
                # Album cards use the catalog player. The Eagle folder links directly to the source.
                if label == 'album':
                    assert video_url.path == f'/watch/{video_id}/'
                    assert parse_qs(video_url.query)['mode'] == ['general']
                else:
                    assert video_url.path == '/EAGLE_video/video/'
                assert urlsplit(parse_qs(video_url.query)['return_to'][0]).path == path
                if review:
                    page.screenshot(path=str(Path(review) / f'{label}-grid-{width}.png'))

                one_column = page.get_by_role('button', name='1 欄（連續閱讀）')
                one_column.click()
                expect(gallery).to_have_attribute('data-gallery-view', 'list')
                expect(one_column).to_have_attribute('aria-pressed', 'true')
                expect(gallery.locator('.gallery-image-inline img').first).to_have_js_property('naturalWidth', 640)
                player = gallery.locator('video[controls]')
                player.scroll_into_view_if_needed()
                expect(player).to_have_js_property('videoWidth', 160)
                player.evaluate('video => { video.muted = true; return video.play(); }')
                expect(player).to_have_js_property('paused', False)
                player.evaluate('video => video.pause()')
                if review:
                    page.screenshot(path=str(Path(review) / f'{label}-continuous-{width}.png'))
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                columns.press('Enter')
                expect(gallery).to_have_attribute('data-gallery-view', 'grid')
                expect(covers.first).to_be_visible()
            assert not errors
            browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=3)
        server.server_close()


@pytest.mark.parametrize(('width', 'ui'), [(1280, 'workbench'), (1440, 'baseline')])
@pytest.mark.parametrize('surface', ['gallery', 'overview', 'album'])
def test_album_large_thumbnails_update_in_place_after_background_worker(albums, tmp_path, monkeypatch, width, ui, surface):
    app, _, db, _, _, book, pages = book_data(albums)
    in_overview = surface == 'overview'
    batch_size = 24 if in_overview else 12
    ready_id, pending_id, appended_id = [pages[i]['id'] for i in (0, 1, batch_size)]
    monkeypatch.setenv('FLOWINONE_DATA_DIR', str(tmp_path / 'data'))
    app.config['FLOWINONE_MEDIA_ROOTS'] = [str(tmp_path)]
    if in_overview:
        monkeypatch.setattr('src.flowinone.catalog.api.get_eagle_image_details', lambda _: (
            {}, SimpleNamespace(source_url='/static/default_thumbnail.svg')))
    with db.write_transaction() as conn:
        for item_id, filename in [(ready_id, 'ready'), (pending_id, 'pending'), (appended_id, 'appended')]:
            original = tmp_path / f'{filename}.jpg'
            Image.new('RGB', (900, 1800), 'teal').save(original)
            if filename == 'ready':
                Image.new('RGB', (320, 480), 'navy').save(tmp_path / 'ready_thumbnail.png')
            conn.execute(text('UPDATE catalog_items SET thumbnail_ref=:ref WHERE id=:id'),
                         {'ref': _build_thumbnail_route(original), 'id': item_id})

    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f'http://127.0.0.1:{server.server_port}'
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel='chrome', headless=True)
            page = browser.new_page(viewport={'width': width, 'height': 900})
            requests = []
            page.on('request', lambda request: requests.append((request.method, urlsplit(request.url).path)))
            url = f'{base}/albums/{book}/?mode=general&source=eagle&ui={ui}&limit={batch_size}&shape=auto'
            page.goto(url + {'overview': '&reader=1', 'gallery': '&view=grid', 'album': ''}[surface])
            if in_overview:
                page.get_by_role('button', name='縮圖總覽').press('Enter')
                gallery = page.get_by_role('dialog', name='縮圖總覽')
                expect(gallery).to_be_visible()
            else:
                gallery = page.locator('.media-gallery')
            ready, pending, appended = [gallery.locator(f'#item-{item} .gallery-card-media img')
                                        for item in (ready_id, pending_id, appended_id)]
            expect(ready).to_have_js_property('naturalWidth', 320)
            ready_src = ready.get_attribute('src')
            original_node = pending.element_handle()
            pending.evaluate('(image) => image.decode()')
            expect(pending).to_have_js_property('naturalHeight', 1800)
            assert pending.get_attribute('src').endswith('?fallback=album')
            gallery.locator('[data-browse-next]').click()
            appended.scroll_into_view_if_needed()
            appended.evaluate('(image) => image.decode()')
            expect(appended).to_have_js_property('naturalHeight', 1800)
            if in_overview:
                gallery.evaluate('dialog => dialog.scrollTop = Math.min(100, dialog.scrollHeight - dialog.clientHeight)')
            page.evaluate('new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))')
            placeholder = pending.bounding_box()
            scroll = gallery.evaluate('dialog => dialog.scrollTop') if in_overview else page.evaluate('scrollY')
            anchor_top = appended.bounding_box()['y']
            time_origin = page.evaluate('performance.timeOrigin')
            assert scroll > 0
            # A busy SQLite writer can defer enqueue until the browser's next HEAD poll.
            # Let that real retry happen before draining the queue with our one-shot worker.
            deadline = monotonic() + 10
            while monotonic() < deadline:
                with db.engine.connect() as conn:
                    queued = conn.scalar(text(
                        "SELECT count(*) FROM processing_jobs WHERE job_type='catalog_image_thumbnail' AND status='pending'"
                    ))
                if queued == 2:
                    break
                page.wait_for_timeout(100)
            assert ResourceWorker(db).run_until_idle() == 2

            for updated in (pending, appended):
                expect(updated).to_have_js_property('naturalHeight', 640, timeout=15000)
                expect(updated).to_have_attribute('src', re.compile(r'[?&]thumbnail_version='))
            assert original_node.evaluate('(image) => image.isConnected && image.naturalHeight === 640')
            for axis in ('width', 'height'):
                assert pending.bounding_box()[axis] == pytest.approx(placeholder[axis], abs=1)
            assert page.evaluate('performance.timeOrigin') == time_origin
            current_scroll = gallery.evaluate('dialog => dialog.scrollTop') if in_overview else page.evaluate('scrollY')
            assert current_scroll == pytest.approx(scroll, abs=1)
            assert appended.bounding_box()['y'] == pytest.approx(anchor_top, abs=1)
            if in_overview:
                expect(gallery).to_be_visible()
            expect(ready).to_have_attribute('src', ready_src)
            assert [method for method, path in requests if path.endswith('/ready.jpg')] == ['GET']
            browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=3)
        server.server_close()


@pytest.mark.parametrize(('width', 'ui'), [(1280, 'workbench'), (1440, 'baseline')])
def test_two_column_album_loads_originals_at_full_column_width(albums, width, ui):
    app, _, _, _, _, book, pages = book_data(albums)
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f'http://127.0.0.1:{server.server_port}'
    first, second, third = [row['id'] for row in pages[:3]]
    requests = []

    def original(route):
        item_id = urlsplit(route.request.url).path.split('/')[-2]
        requests.append(item_id)
        w, h, color = (800, 1200, '#31586a') if item_id == first else (1200, 800, '#8a6955')
        route.fulfill(content_type='image/svg+xml', body=(
            f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{h}">'
            f'<rect width="100%" height="100%" fill="{color}"/></svg>'
        ))

    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel='chrome', headless=True)
            page = browser.new_page(viewport={'width': width, 'height': 900})
            page.route('**/catalog/items/*/image?*', original)
            page.goto(f'{base}/albums/{book}/?mode=general&source=eagle&ui={ui}&limit=2&shape=square&view=grid')
            first_card, second_card = [page.locator(f'#item-{item}') for item in (first, second)]
            first_cover = first_card.locator('.gallery-card-media')
            expect(first_cover).to_be_visible()
            assert not requests
            columns = page.locator('[data-gallery-columns-option="2"]')
            columns.press('Enter')
            for card, w, h in ((first_card, 800, 1200), (second_card, 1200, 800)):
                image = card.locator('.gallery-image-inline img')
                expect(card.locator('.gallery-card-media')).to_be_hidden()
                expect(image).to_have_js_property('naturalWidth', w)
                expect(image).to_be_visible()
                bounds = image.bounding_box()
                assert bounds['width'] == pytest.approx(card.bounding_box()['width'], abs=1)
                assert bounds['width'] / bounds['height'] == pytest.approx(w / h, abs=.01)
            assert first_card.bounding_box()['y'] == pytest.approx(second_card.bounding_box()['y'], abs=1)
            assert first_card.bounding_box()['x'] < second_card.bounding_box()['x']
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            if review := os.environ.get('FLOWINONE_REVIEW_DIR'):
                page.screenshot(path=str(Path(review) / f'album-two-columns-{width}.png'))

            opener = first_card.locator('.gallery-image-inline')
            opener.press('Enter')
            viewer = page.get_by_role('dialog', name='圖片檢視器')
            expect(viewer.locator('[data-gallery-image-position]')).to_have_text('第 1／100 張')
            stage = viewer.locator('[data-image-stage]')
            picture = stage.locator('img')
            scale = viewer.locator('[data-image-fit]')
            zoom_in = viewer.get_by_role('button', name='放大', exact=True)
            zoom_in.click()
            expect(scale).to_have_text('150% · 重設')
            page.keyboard.press('=')
            expect(scale).to_have_text('200% · 重設')
            page.keyboard.press('-')
            expect(scale).to_have_text('150% · 重設')
            bounds = stage.bounding_box()
            x, y = bounds['x'] + bounds['width'] / 2, bounds['y'] + bounds['height'] / 2
            scroll_top = stage.evaluate('(el) => el.scrollTop')
            page.mouse.move(x, y)
            page.mouse.down()
            page.mouse.move(x, y - 80, steps=4)
            page.mouse.up()
            assert stage.evaluate('(el) => el.scrollTop') > scroll_top
            expect(scale).to_have_text('150% · 重設')
            if review:
                page.screenshot(path=str(Path(review) / f'album-zoom-{width}.png'))
            page.keyboard.press('0')
            expect(scale).to_have_text('適合視窗')
            assert stage.evaluate('(el) => el.scrollTop === 0')
            zoom_in.focus()
            for _ in range(6):
                page.keyboard.press('+')
            expect(scale).to_have_text('400% · 重設')
            expect(zoom_in).to_be_disabled()
            page.keyboard.press('-')
            expect(scale).to_have_text('350% · 重設')
            scale.click()
            picture.click()
            expect(scale).to_have_text('200% · 重設')
            picture.click()
            expect(scale).to_have_text('適合視窗')
            picture.click()
            page.keyboard.press('Escape')
            expect(opener).to_be_focused()
            expect(opener).to_be_in_viewport()
            opener.press('Enter')
            expect(viewer.locator('[data-gallery-image-position]')).to_have_text('第 1／100 張')
            expect(scale).to_have_text('適合視窗')
            viewer.get_by_role('button', name='關閉').click()
            expect(opener).to_be_focused()

            page.locator('[data-browse-next]').click()
            expect(page.locator(f'#item-{third} .gallery-image-inline img')).to_have_attribute('src', re.compile(third))
            page.locator('[data-gallery-columns-option="4"]').click()
            expect(first_cover).to_be_visible()
            expect(opener).to_be_hidden()
            browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=3)


@pytest.mark.parametrize(('width', 'ui'), [(1280, 'workbench'), (1440, 'baseline')])
def test_album_start_preload_continue_and_focus_last_thumbnail(albums, width, ui):
    app, _, db, _, _, book, pages = book_data(albums)
    source_url = 'https://publisher.test/gallery/42?series=7&lang=zh#cover'
    with db.write_transaction() as conn:
        conn.execute(text("""UPDATE catalog_origins SET original_url=:url
            WHERE source_kind='eagle' AND source_key LIKE 'page-%'"""), {'url': source_url})
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f'http://127.0.0.1:{server.server_port}'
    album_url = f'{base}/albums/{book}/?mode=general&source=eagle&ui={ui}&view=grid'
    first, second = [row['id'] for row in pages[:2]]
    last_in_batch, next_batch = [row['id'] for row in pages[47:49]]
    requests = []
    pending = []

    def deliver(route):
        route.fulfill(content_type='image/svg+xml', headers={'Cache-Control': 'no-store'},
                      body='<svg xmlns="http://www.w3.org/2000/svg" width="320" height="240"/>')

    def capture(route):
        item_id = route.request.url.split('/items/')[1].split('/')[0]
        requests.append(item_id)
        if item_id == second and not pending:
            pending.append(route)
        else:
            deliver(route)

    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel='chrome', headless=True)
            page = browser.new_page(viewport={'width': width, 'height': 900})
            page.route(re.compile(r'/catalog/items/[^/]+/image\?'), capture)

            page.context.route('https://publisher.test/**', lambda route: route.fulfill(body='Gallery 42'))
            page.goto(album_url)
            original_link = page.get_by_role('link', name='開啟原站', exact=True)
            expect(original_link).to_have_attribute('href', source_url)
            with page.expect_popup() as opened:
                original_link.click()
            expect(opened.value).to_have_url(source_url)
            assert opened.value.evaluate('window.opener === null')
            opened.value.close()
            assert page.url == album_url
            start = page.get_by_role('button', name='從第一張看')
            resume = page.get_by_role('link', name='繼續看')
            first_cover = page.locator(f'#item-{first} button.gallery-card-media')
            expect(start).to_be_in_viewport()
            expect(resume).to_have_count(0)
            expect(first_cover).to_be_in_viewport()
            check_card_menu(page, page.locator(f'#item-{first}'))
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            favorite = page.locator('.album-heading .favorite-button')
            expect(favorite).to_have_attribute('aria-pressed', 'false')
            favorite.click()
            expect(favorite).to_have_attribute('aria-pressed', 'true')
            if review := os.environ.get('FLOWINONE_REVIEW_DIR'):
                page.screenshot(path=str(Path(review) / f'album-start-{width}.png'))

            with page.expect_request(lambda request: f'/items/{second}/image?' in request.url):
                start.click()
            viewer = page.get_by_role('dialog', name='圖片檢視器')
            position = viewer.locator('[data-gallery-image-position]')
            expect(position).to_have_text('第 1／100 張')
            original = viewer.locator('img')
            expect(original).to_have_attribute('src', re.compile(first))
            expect(viewer.get_by_role('button', name='上一張')).to_be_disabled()
            scale = viewer.locator('[data-image-fit]')
            page.keyboard.press('+')
            expect(scale).to_have_text('150% · 重設')
            page.keyboard.press('ArrowRight')
            expect(original).to_have_attribute('src', re.compile(first))
            expect(position).to_have_text('第 1／100 張')
            expect(scale).to_have_text('150% · 重設')
            deliver(pending[0])
            expect(position).to_have_text('第 2／100 張')
            expect(original).to_have_attribute('src', re.compile(second))
            expect(scale).to_have_text('適合視窗')
            assert viewer.locator('[data-image-stage]').evaluate('(el) => el.scrollLeft === 0 && el.scrollTop === 0')
            assert requests.count(second) == 1
            page.keyboard.press('Escape')
            second_cover = page.locator(f'#item-{second} button.gallery-card-media')
            expect(second_cover).to_be_focused()
            expect(resume).to_be_visible()
            expect(page.locator('[data-reading-status]')).to_have_text('已保存第 2／100 頁')

            page.reload()
            expect(favorite).to_have_attribute('aria-pressed', 'true')
            favorite.press('Space')
            expect(favorite).to_have_attribute('aria-pressed', 'false')
            completed = page.locator('[data-reading-complete]')
            completed.click()
            expect(completed).to_have_text('標記未讀完')
            completed.press('Enter')
            expect(completed).to_have_text('標記讀完')
            resume.press('Enter')
            expect(position).to_have_text('第 2／100 張')
            page.keyboard.press('Escape')
            expect(second_cover).to_be_focused()

            page.locator(f'#item-{last_in_batch} button.gallery-card-media').click()
            expect(position).to_have_text('第 48／100 張')
            page.keyboard.press('ArrowRight')
            expect(position).to_have_text('第 49／100 張')
            assert page.locator(f'#item-{next_batch}').count() == 0
            page.keyboard.press('Escape')
            next_cover = page.locator(f'#item-{next_batch} button.gallery-card-media')
            expect(next_cover).to_be_focused()
            expect(next_cover).to_be_in_viewport()
            expect(viewer).not_to_be_visible()
            target = urlsplit(page.url)
            assert target.fragment == f'item-{next_batch}'
            assert parse_qs(target.query)['cursor']
            browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=3)


@pytest.mark.parametrize(('width', 'ui', 'deferred'), [(1280, 'baseline', False), (1440, 'workbench', True)])
def test_album_last_image_offers_continuation_and_related_albums(albums, monkeypatch, width, ui, deferred):
    app, _, db, sync, _, _, folders, items, signature, _ = albums
    folders['night'] = {'name': '夜景攝影筆記', 'parent_id': None, 'description': ''}
    items.append({'id': 'night-1', 'name': '1.jpg', 'folders': ['night'], 'media_type': 'image'})
    assert sync.sync(['eagle'])['eagle']['status'] == 'complete'
    _, _, _, reading, query, book, pages = book_data(albums)
    next_id = reading.for_origin('eagle', album_source_key(signature, 'child'))
    related_id = reading.for_origin('eagle', album_source_key(signature, 'night'))
    classification = ClassificationService(db)
    classification.replace_tags(book, ['續讀集合', '夜景攝影'])
    classification.replace_tags(next_id, ['續讀集合'])
    classification.replace_tags(related_id, ['夜景攝影'])
    query = replace(query, reverse=True, tags=('續讀集合',))
    reading.save(book, query, member_id=pages[-2]['id'], context=query)
    monkeypatch.setattr(CatalogService, 'has_large_inventory', lambda self: deferred)
    back = '/navigator/?' + urlencode(query_pairs(query))
    args = urlencode({'mode': 'general', 'source': 'eagle', 'return_to': back, 'ui': ui})

    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f'http://127.0.0.1:{server.server_port}'
    url = f'{base}/albums/{book}/?{args}'
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel='chrome', headless=True)
            page = browser.new_page(viewport={'width': width, 'height': 900})
            page.route(re.compile(r'/catalog/items/[^/]+/image\?'), lambda route: route.fulfill(
                content_type='image/svg+xml',
                body='<svg xmlns="http://www.w3.org/2000/svg" width="640" height="480"/>',
            ))
            viewer = page.get_by_role('dialog', name='圖片檢視器')
            position = viewer.locator('[data-gallery-image-position]')
            next_book = viewer.get_by_role('link', name='同主題下一本', exact=False)
            see_related = viewer.get_by_role('button', name='看相關圖集')

            assert page.goto(url + '&q=99.jpg').ok
            page.get_by_role('button', name='從第一張看').click()
            expect(position).to_have_text('第 1／1 張')
            expect(see_related).to_be_hidden()
            expect(next_book).to_be_hidden()

            assert page.goto(url).ok
            page.get_by_role('link', name='繼續看').press('Enter')
            expect(position).to_have_text('第 99／100 張')
            expect(next_book).to_be_hidden()
            expect(see_related).to_be_hidden()
            page.keyboard.press('ArrowRight')
            expect(position).to_have_text('第 100／100 張')
            expect(next_book).to_be_in_viewport()
            expect(next_book).to_have_attribute('href', re.compile(f'/albums/{next_id}/'))
            expect(see_related).to_be_in_viewport()
            next_book.focus()
            page.keyboard.press('ArrowLeft')
            expect(position).to_have_text('第 99／100 張')
            expect(viewer.get_by_role('button', name='關閉')).to_be_focused()
            page.keyboard.press('ArrowRight')
            expect(position).to_have_text('第 100／100 張')
            if review := os.environ.get('FLOWINONE_REVIEW_DIR'):
                page.screenshot(path=str(Path(review) / f'album-final-image-{width}.png'))

            see_related.press('Enter')
            expect(viewer).to_be_hidden()
            heading = page.get_by_role('heading', name='接著看', exact=True)
            expect(heading).to_be_focused()
            expect(heading).to_be_in_viewport()
            related = page.locator(f'[data-related-album="{related_id}"]')
            expect(related).to_be_in_viewport()
            assert page.locator(f'[data-related-album="{next_id}"]').count() == 0
            if review:
                page.screenshot(path=str(Path(review) / f'album-final-related-{width}.png'))
            related.click()
            page.wait_for_url(f'**/albums/{related_id}/**')
            page.go_back()
            page.wait_for_url(f'**/albums/{book}/**')
            expect(page.locator('[data-reading-status]')).to_contain_text('第 100／100 頁')
            page.get_by_role('link', name='繼續看').click()
            expect(position).to_have_text('第 100／100 張')
            next_book.click()
            page.wait_for_url(f'**/albums/{next_id}/**')
            return_to, = parse_qs(urlsplit(page.url).query)['return_to']
            return_path = urlsplit(return_to)
            return_params = parse_qs(return_path.query)
            assert return_path.path == '/navigator/'
            assert {key: value for key, value in return_params.items() if key != 'ui'} == parse_qs(urlsplit(back).query)
            browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=3)


@pytest.mark.parametrize('width',[1280,1440])
@pytest.mark.parametrize('ui',['baseline','workbench'])
def test_resume_later_album_page_next_book_and_video_time(albums,tmp_path,monkeypatch,width,ui):
    app,_,db,reading,query,book,pages=book_data(albums)
    query=replace(query,reverse=True)
    reading.save(book,query,member_id=pages[79]['id'],context=query)
    clip=tmp_path/'continuation.mp4'
    subprocess.run(['ffmpeg','-loglevel','error','-f','lavfi','-i','color=c=blue:s=64x64:r=5',
                    '-t','20','-c:v','libx264','-pix_fmt','yuv420p',str(clip)],check=True)
    app.config['FLOWINONE_MEDIA_ROOTS']=[str(tmp_path)]
    monkeypatch.setattr('src.flowinone.catalog.api.get_eagle_image_details',lambda _: (
        {}, SimpleNamespace(source_url='/static/default_thumbnail.svg')))
    monkeypatch.setattr('src.flowinone.web.eagle.get_eagle_video_details',lambda _: (
        {'name':'Continuation test clip','fileName':'continuation.mp4','ext':'mp4'},
        {'source_url':'/serve_video/'+str(clip).lstrip('/'),'mime_type':'video/mp4'}))
    from sqlalchemy import text
    with db.engine.connect() as conn:
        video=conn.execute(text("SELECT catalog_item_id FROM catalog_origins WHERE source_key='video'")).scalar()
    reading.save(video,query,position=8,duration=20,context=query)
    server=make_server('127.0.0.1',0,app,threaded=True)
    thread=Thread(target=server.serve_forever,daemon=True);thread.start()
    base=f'http://127.0.0.1:{server.server_port}'
    review=Path(os.environ['FLOWINONE_REVIEW_DIR']) if os.environ.get('FLOWINONE_REVIEW_DIR') else None
    if review:review.mkdir(parents=True,exist_ok=True)
    try:
        with sync_playwright() as p:
            browser=p.chromium.launch(channel='chrome',headless=True)
            context=browser.new_context(viewport={'width':width,'height':900})
            page=context.new_page();errors=[]
            page.on('pageerror',lambda error:errors.append(str(error)))
            page.add_init_script("localStorage.setItem('flowinone-gallery-view', 'list'); localStorage.setItem('flowinone-gallery-view-album', 'list');")
            page.goto(base+f'/catalog/items/{book}/resume/?source=eagle&ui='+ui,wait_until='networkidle')
            grid = page.locator('[data-gallery-view]')
            expect(grid).to_have_attribute('data-gallery-view', 'grid')
            stage = page.locator('[data-single-album-reader]')
            position = stage.locator('[data-album-page-counter]')
            expect(position).to_have_text('第 80／100 頁')
            expect(stage.locator('img')).to_be_in_viewport()
            expect(page.locator('[data-album-reader]')).not_to_be_in_viewport()
            reader_url = page.url
            page.keyboard.press('ArrowRight')
            expect(position).to_have_text('第 81／100 頁')
            expect(page.locator('[data-reading-status]')).to_have_text('已保存第 81／100 頁')
            page.keyboard.press('ArrowLeft')
            expect(position).to_have_text('第 80／100 頁')
            expect(page.locator('[data-reading-status]')).to_have_text('已保存第 80／100 頁')
            if review:page.screenshot(path=str(review/f'album-image-{ui}-{width}.png'))
            stage.get_by_role('button', name='縮圖總覽').press('Enter')
            overview = page.get_by_role('dialog', name='縮圖總覽')
            expect(overview.locator(f'#item-{pages[79]["id"]} [aria-current=page]')).to_be_focused()
            first_thumbnails = overview.get_by_role('link', name='從第一批瀏覽縮圖')
            assert 'cursor' not in parse_qs(urlsplit(first_thumbnails.get_attribute('href')).query)
            if width == 1280 and ui == 'baseline':
                first_thumbnails.click()
                expect(overview.locator(f'#item-{pages[0]["id"]} .gallery-card-media')).to_be_visible()
                expect(position).to_have_text('第 80／100 頁')
                reader_url = page.url
            page.keyboard.press('Escape')
            expect(overview).not_to_be_visible()
            expect(stage.get_by_role('button', name='縮圖總覽')).to_be_focused()
            assert page.url == reader_url
            page.locator('[data-reading-complete]').scroll_into_view_if_needed()
            page.locator('[data-reading-complete]').click()
            expect(page.locator('[data-reading-status]')).to_have_text('已讀完')
            assert page.locator('.album-related [data-reading-next]').count()==1
            # One-page search captures the reader controls.
            current=urlsplit(page.url)
            pairs=[(k,v) for k,v in parse_qsl(current.query) if k not in {'cursor','q','resume_page'}]+[('q','80.jpg')]
            page.goto(base+current.path+'?'+urlencode(pairs),wait_until='networkidle')
            if review:page.screenshot(path=str(review/f'reading-{ui}-{width}.png'),full_page=True)
            with page.expect_navigation(wait_until='networkidle'):
                page.locator('[data-reading-next]').click()
            assert 'collection%3Ageneral-all' in page.locator('[data-album-return]').get_attribute('href')
            page.goto(base+'/EAGLE_video/video/?'+urlencode({'ui':ui,'return_to':'/navigator/?'+urlencode({'target':'collection:general-all','mode':'general','source':'eagle'})}),wait_until='networkidle')
            player=page.locator('.media-reading-stage video')
            page.wait_for_function('document.querySelector(".media-reading-stage video").currentTime>=7.9')
            player.evaluate('(video)=>video.play()')
            player.evaluate('(video)=>{video.currentTime=12;video.pause()}')
            expect(page.locator('[data-reading-status]')).to_contain_text('已保存 0:12')
            page.reload(wait_until='networkidle')
            page.wait_for_function('document.querySelector(".media-reading-stage video").currentTime>=11.9')
            page.wait_for_function('(()=>{const v=document.querySelector(".media-reading-stage video");return !v.seeking && v.readyState>=3})()')
            # Exercise the resumed playback, then capture a decoded, paused frame.
            player.evaluate('(video)=>video.play()')
            page.wait_for_function('document.querySelector(".media-reading-stage video").currentTime>=12.4')
            player.evaluate('(video)=>video.pause()')
            expect(page.locator('[data-reading-status]')).to_contain_text('已保存 0:12')
            assert page.locator('html').get_attribute('data-ui')==ui
            assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
            if review:page.screenshot(path=str(review/f'video-resume-{ui}-{width}.png'),full_page=True)
            assert not errors
            browser.close()
    finally:
        server.shutdown();thread.join(timeout=3)


@pytest.mark.parametrize(('width', 'ui'), [(1280, 'baseline'), (1440, 'workbench')])
def test_eagle_management_desktop(albums, tmp_path, monkeypatch, width, ui):
    app, _, _, sync, _, _, folders, items, *_ = albums
    _, _, _, _, _, book, _ = book_data(albums)
    app.config['FLOWINONE_MEDIA_ROOTS'] = [str(tmp_path)]
    poster = tmp_path / 'portrait.jpg'
    Image.new('RGB', (320, 480), 'teal').save(poster)
    cover = f'/serve_image/{str(poster).lstrip("/")}'
    monkeypatch.setattr('src.flowinone.catalog.eagle_folder_covers.eagle_folder_covers',
                        lambda db, ids, mode: {key: cover for key in ids})

    def children(parent):
        return [dict(id=key, name=value['name'], media_type='folder', url=f'/EAGLE_folder/{key}/')
                for key, value in folders.items() if value['parent_id'] == parent]

    def folder(key, offset, limit):
        chain = []
        ancestor = folders[key]['parent_id']
        while ancestor:
            chain.insert(0, {'id': ancestor, 'name': folders[ancestor]['name']})
            ancestor = folders[ancestor]['parent_id']
        files = [dict(item, thumbnail_route=cover) for item in items if item['id'] in ('page-1', 'video')]
        return {'name': folders[key]['name'], 'folders': chain, 'category': 'folder'}, files

    next(item for item in items if item['id'] == 'loose')['folders'] = ['parent']
    assert sync.sync(['eagle'])['eagle']['status'] == 'complete'
    folders['nsfw-root'] = {'name': 'NSFW', 'parent_id': None, 'description': ''}
    monkeypatch.setattr('src.flowinone.web.eagle.get_eagle_folders', lambda: ({'name': 'Root'}, children(None)))
    monkeypatch.setattr('src.flowinone.web.eagle.get_eagle_images_by_folderid', folder)
    monkeypatch.setattr('src.flowinone.web.eagle.get_subfolders_info', children)
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel='chrome')
            page = browser.new_page(viewport={'width': width, 'height': 900})
            base = f'http://127.0.0.1:{server.server_port}'
            args = f'mode=general&source=eagle&ui={ui}'
            assert page.goto(f'{base}/home/nsfw/?ui={ui}').ok
            page.locator('#sidebar-toggle').click()
            page.locator('#app-sidebar').get_by_role('link', name='Eagle 管理', exact=True).click()
            assert urlsplit(page.url).path == '/EAGLE_folders/'
            assert 'mode' not in parse_qs(urlsplit(page.url).query)
            for card in ['parent', 'nsfw-root']:
                expect(page.locator('#item-' + card)).to_be_visible()
            page.locator('.app-settings').click()
            expect(page.locator('#browse-mode-form')).to_have_count(0)
            page.get_by_role('tab', name='來源與同步').click()
            page.locator('dialog.workspace').get_by_role('link', name='Eagle 管理', exact=True).click()
            expect(page.frame_locator('dialog.workspace iframe').locator('#item-parent')).to_be_visible()
            page.locator('[data-workspace-close]').click()
            assert urlsplit(page.url).path == '/EAGLE_folders/'
            expect(page.locator('#browse-mode-form')).to_have_count(0)
            assert page.goto(f'{base}/EAGLE_folders/?mode=nsfw&ui={ui}').ok
            expect(page.locator('#item-parent')).to_be_visible()
            check_card_menu(page, page.locator('#item-nsfw-root'))
            assert page.goto(f'{base}/EAGLE_folders/?{args}').ok
            expect(page.locator('#item-nsfw-root')).to_be_visible()
            img = page.locator('#item-parent .gallery-card-media img')
            img.evaluate('async i => {i.loading="eager"; await i.decode()}')
            assert img.evaluate('i => [i.naturalWidth,i.naturalHeight]') == [320, 480]
            assert img.evaluate('i => getComputedStyle(i).objectFit') == 'contain'
            expect(page.locator('#item-empty [data-open-album]')).to_have_count(0)
            assert page.goto(f'{base}/EAGLE_folders/?{args}&names=hide').ok
            parent_link = page.locator('#item-parent [data-open-album]')
            expect(parent_link).to_be_visible()
            parent_link.press('Enter')
            page.wait_for_url('**/albums/**')
            expect(page.locator('#album-title')).to_have_text(folders['parent']['name'])
            page.locator('[data-album-return]').first.click()
            page.wait_for_url('**/EAGLE_folders/**')
            assert urlsplit(page.url).fragment == 'item-parent'
            assert page.goto(f'{base}/EAGLE_folders/?{args}').ok
            check_card_menu(page, page.locator('#item-parent'))
            page.locator('#item-parent .gallery-card-media').click()
            crumbs = page.get_by_role('navigation', name='管理路徑')
            expect(crumbs.get_by_role('link')).to_have_text(['全部資料夾'])
            crumbs.get_by_role('link').press('Enter')
            page.wait_for_url('**/EAGLE_folders/**')
            assert page.goto(f'{base}/EAGLE_folder/work/?{args}&offset=1').ok
            expect(crumbs.get_by_role('link')).to_have_text(['全部資料夾', '分類'])
            expect(page.locator('[data-eagle-children] #item-child')).to_be_visible()
            check_card_menu(page, page.locator('[data-eagle-children] #item-child'))
            check_card_menu(page, page.locator('[data-gallery-view] [data-card-type=image]').first)
            check_card_menu(page, page.locator('[data-gallery-view] [data-card-type=video]').first)
            expect(page.locator('#navigator-results-heading')).to_contain_text('2 個項目')
            child_link = page.locator('#item-child [data-open-album]')
            expect(child_link).to_be_visible()
            folder_url = page.url
            page.goto(folder_url + '&names=hide')
            expect(child_link).to_be_visible()
            child_link.click()
            page.wait_for_url('**/albums/**')
            expect(page.locator('#album-title')).to_have_text(folders['child']['name'])
            page.locator('[data-album-return]').first.click()
            page.wait_for_url('**/EAGLE_folder/work/**')
            assert urlsplit(page.url).fragment == 'item-child'
            page.goto(folder_url)
            if review := os.environ.get('FLOWINONE_REVIEW_DIR'):
                page.screenshot(path=str(Path(review) / f'eagle-management-{width}.png'))
            page.context.grant_permissions(['clipboard-read', 'clipboard-write'])
            page.get_by_text('資料夾操作', exact=True).click()
            for label, value in [('複製資料夾 ID', 'work'), ('複製資料夾路徑', '全部資料夾 / 分類 / ' + folders['work']['name'])]:
                page.get_by_role('button', name=label).click()
                expect(page.locator('[data-copy-result]')).to_have_text('已複製')
                assert page.evaluate('navigator.clipboard.readText()') == value
            page.get_by_text('資料夾操作', exact=True).click()
            grid = page.locator('[data-gallery-view]')
            expect(grid.locator('[data-card-type=folder]')).to_have_count(0)
            page.get_by_role('button', name='影片', exact=True).click()
            expect(grid.locator('[data-card-type=image]')).to_be_hidden()
            expect(grid.locator('[data-card-type=video]')).to_be_visible()
            page.locator('[data-browse-filter]').fill('1.jpg')
            expect(grid.locator('[data-card-type=video]')).to_be_hidden()
            expect(page.locator('[data-eagle-children]')).to_be_hidden()
            page.locator('[data-browse-filter]').clear()
            expect(grid.locator('[data-card-type=image]')).to_be_hidden()
            page.locator('.eagle-title').get_by_role('link', name='開啟圖集').click()
            page.wait_for_url(f'**/albums/{book}/**')
            back = urlsplit(page.locator('[data-album-return]').first.get_attribute('href'))
            assert back.path == '/EAGLE_folder/work/' and parse_qs(back.query)['offset'] == ['1']
            page.get_by_role('link', name='EAGLE 資料夾', exact=True).click()
            page.wait_for_url('**/EAGLE_folder/work/**')
            page.get_by_role('link', name='上一層').click()
            page.wait_for_url('**/EAGLE_folder/parent/**')
            params = parse_qs(urlsplit(page.url).query)
            assert 'mode' not in params and params['ui'] == [ui] and params['source'] == ['eagle']
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            browser.close()
    finally:
        server.shutdown()
        thread.join()


@pytest.mark.parametrize(('width', 'ui'), [(1280, 'baseline'), (1440, 'workbench')])
def test_large_album_original_link_loads_after_gallery(albums, monkeypatch, width, ui):
    app, _, db, _, _, _, _, _, _, _ = albums
    _, _, _, _, _, book, pages = book_data(albums)
    gallery = 'https://publisher.test/album/7'
    with db.write_transaction() as conn:
        conn.execute(text("UPDATE catalog_origins SET original_url=:url WHERE catalog_item_id=:id"),
                     {'url': gallery, 'id': pages[0]['id']})
    monkeypatch.setattr(CatalogService, 'has_large_inventory', lambda self: True)
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel='chrome', headless=True)
            page = browser.new_page(viewport={'width': width, 'height': 900})
            base = f'http://127.0.0.1:{server.server_port}'
            page.context.route('https://publisher.test/**', lambda route: route.fulfill(body='Fixture'))
            page.goto(f'{base}/navigator/?channel=album&mode=general&source=eagle&ui={ui}')
            card = page.locator(f'#item-{book}')
            card.hover()
            original = card.locator('.album-source-link')
            expect(card.locator('.gallery-original-link')).to_be_hidden()
            expect(original).to_have_attribute('href', gallery)
            with page.expect_popup() as popup:
                original.click()
            expect(popup.value).to_have_url(gallery)
            popup.value.close()
            card.locator('.gallery-card-more summary').press('Enter')
            expect(card.locator('.gallery-card-open')).to_have_attribute('href', gallery)
            expect(card.locator('[data-card-copy]')).to_be_visible()
            page.evaluate('''Object.defineProperty(navigator, 'clipboard', {
                value: {writeText: async url => { window.copiedUrl = url; }}
            })''')
            card.locator('[data-card-copy]').click()
            assert page.evaluate('window.copiedUrl') == gallery
            expect(page.get_by_text('無原站連結', exact=True).first).to_be_visible()
            page.goto(page.url + '&names=hide')
            card.hover()
            expect(original).to_be_hidden()
            expect(card.locator('.gallery-original-link')).to_have_attribute('href', gallery)
            expect(card.locator('.gallery-original-link')).to_have_css('opacity', '1')
            pending = []
            page.route('**/albums/*/original?*', lambda route: pending.append(route))
            url = f'http://127.0.0.1:{server.server_port}/albums/{book}/?mode=general&source=eagle&ui={ui}'
            with page.expect_request('**/albums/*/original?*', timeout=5000):
                assert page.goto(url, wait_until='domcontentloaded').ok
            expect(page.locator('.gallery-card-media').first).to_be_visible()
            link = page.locator('.album-heading .media-origin')
            expect(link).to_have_count(0)
            pending.pop().continue_()
            expect(link).to_have_attribute('href', gallery)
            expect(link).to_have_attribute('target', '_blank')
            page.unroute('**/albums/*/original?*')
            page.goto(url + '&reader=1')
            reader_link = page.locator('.album-reader-toolbar .media-origin')
            expect(reader_link).to_have_attribute('href', gallery)
            expect(reader_link).to_be_in_viewport()
            browser.close()
    finally:
        server.shutdown()
        thread.join()
