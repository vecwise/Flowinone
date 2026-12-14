"""Desktop album continuation and real HTML video seek/pause persistence."""
from dataclasses import replace
import os
from pathlib import Path
import re
import subprocess
from threading import Thread
from types import SimpleNamespace
from urllib.parse import parse_qs, urlencode, urlsplit
from PIL import Image
import pytest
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
def test_album_large_thumbnails_update_in_place_after_background_worker(albums, tmp_path, monkeypatch, width, ui):
    app, _, db, _, _, book, pages = book_data(albums)
    ready_id, pending_id, appended_id = [pages[i]['id'] for i in (0, 1, 12)]
    monkeypatch.setenv('FLOWINONE_DATA_DIR', str(tmp_path / 'data'))
    app.config['FLOWINONE_MEDIA_ROOTS'] = [str(tmp_path)]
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
            page.goto(f'{base}/albums/{book}/?mode=non-h&source=eagle&ui={ui}&limit=12&shape=auto')
            ready, pending, appended = [page.locator(f'#item-{item} .gallery-card-media img')
                                        for item in (ready_id, pending_id, appended_id)]
            expect(ready).to_have_js_property('naturalWidth', 320)
            ready_src = ready.get_attribute('src')
            original_node = pending.element_handle()
            pending.evaluate('(image) => image.decode()')
            assert pending.get_attribute('src').endswith('?fallback=album')
            page.locator('[data-browse-next]').click()
            appended.scroll_into_view_if_needed()
            appended.evaluate('(image) => image.decode()')
            page.evaluate('new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))')
            placeholder = pending.bounding_box()
            scroll = page.evaluate('scrollY')
            anchor_top = appended.bounding_box()['y']
            assert scroll > 0
            assert ResourceWorker(db).run_until_idle() == 2

            for updated in (pending, appended):
                expect(updated).to_have_js_property('naturalHeight', 640, timeout=15000)
                expect(updated).to_have_attribute('src', re.compile(r'[?&]thumbnail_version='))
            assert original_node.evaluate('(image) => image.isConnected && image.naturalHeight === 640')
            for axis in ('width', 'height'):
                assert pending.bounding_box()[axis] == pytest.approx(placeholder[axis], abs=1)
            assert page.evaluate('scrollY') == pytest.approx(scroll, abs=1)
            assert appended.bounding_box()['y'] == pytest.approx(anchor_top, abs=1)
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
            page.goto(f'{base}/albums/{book}/?mode=non-h&source=eagle&ui={ui}&limit=2&shape=square')
            first_card, second_card = [page.locator(f'#item-{item}') for item in (first, second)]
            first_cover = first_card.locator('.gallery-card-media')
            expect(first_cover).to_be_visible()
            assert not requests
            columns = page.locator('[data-gallery-columns-option="2"]')
            columns.press('Enter')
            for card, w, h in ((first_card, 800, 1200), (second_card, 1200, 800)):
                image = card.locator('.album-image-inline img')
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

            opener = first_card.locator('.album-image-inline')
            opener.press('Enter')
            viewer = page.get_by_role('dialog', name='圖集圖片')
            expect(viewer.locator('[data-album-image-position]')).to_have_text('第 1／100 張')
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
            expect(viewer.locator('[data-album-image-position]')).to_have_text('第 1／100 張')
            expect(scale).to_have_text('適合視窗')
            viewer.get_by_role('button', name='關閉').click()
            expect(opener).to_be_focused()

            page.locator('[data-browse-next]').click()
            expect(page.locator(f'#item-{third} .album-image-inline img')).to_have_attribute('src', re.compile(third))
            page.locator('[data-gallery-columns-option="4"]').click()
            expect(first_cover).to_be_visible()
            expect(opener).to_be_hidden()
            browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=3)


@pytest.mark.parametrize(('width', 'ui'), [(1280, 'workbench'), (1440, 'baseline')])
def test_album_start_preload_continue_and_focus_last_thumbnail(albums, width, ui):
    app, _, _, _, _, book, pages = book_data(albums)
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f'http://127.0.0.1:{server.server_port}'
    album_url = f'{base}/albums/{book}/?mode=non-h&source=eagle&ui={ui}'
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
            page.goto(album_url)
            start = page.get_by_role('button', name='從第一張看')
            resume = page.get_by_role('link', name='繼續看')
            first_cover = page.locator(f'#item-{first} button.gallery-card-media')
            expect(start).to_be_in_viewport()
            expect(resume).to_have_count(0)
            expect(first_cover).to_be_in_viewport()
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            favorite = page.locator('.album-heading .favorite-button')
            expect(favorite).to_have_attribute('aria-pressed', 'false')
            favorite.click()
            expect(favorite).to_have_attribute('aria-pressed', 'true')
            if review := os.environ.get('FLOWINONE_REVIEW_DIR'):
                page.screenshot(path=str(Path(review) / f'album-start-{width}.png'))

            with page.expect_request(lambda request: f'/items/{second}/image?' in request.url):
                start.click()
            viewer = page.get_by_role('dialog', name='圖集圖片')
            position = viewer.locator('[data-album-image-position]')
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
    args = urlencode({'mode': 'non-h', 'source': 'eagle', 'return_to': back, 'ui': ui})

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
            viewer = page.get_by_role('dialog', name='圖集圖片')
            position = viewer.locator('[data-album-image-position]')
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
            context.add_cookies([{'name':'flowinone_browse_sources','value':'eagle','url':base},
                                 {'name':'flowinone_browse_mode','value':'non-h','url':base}])
            page=context.new_page();errors=[]
            page.on('pageerror',lambda error:errors.append(str(error)))
            page.add_init_script("localStorage.setItem('flowinone-gallery-view', 'list'); localStorage.setItem('flowinone-gallery-view-album', 'list');")
            page.goto(base+f'/catalog/items/{book}/resume/?ui='+ui,wait_until='networkidle')
            grid = page.locator('[data-gallery-view]')
            expect(grid).to_have_attribute('data-gallery-view', 'grid')
            cover = page.locator(f'#item-{pages[79]["id"]} button.gallery-card-media')
            expect(cover).to_be_in_viewport()
            expect(page.locator('[data-album-reader]')).not_to_be_in_viewport()
            reader_url = page.url
            cover.press('Enter')
            viewer = page.get_by_role('dialog', name='圖集圖片')
            expect(viewer.locator('[data-album-image-position]')).to_have_text('第 80／100 張')
            expect(viewer.locator('img')).to_be_visible()
            page.keyboard.press('ArrowRight')
            expect(viewer.locator('[data-album-image-position]')).to_have_text('第 81／100 張')
            expect(page.locator('[data-reading-status]')).to_have_text('已保存第 81／100 頁')
            page.keyboard.press('ArrowLeft')
            expect(viewer.locator('[data-album-image-position]')).to_have_text('第 80／100 張')
            expect(page.locator('[data-reading-status]')).to_have_text('已保存第 80／100 頁')
            if review:page.screenshot(path=str(review/f'album-image-{ui}-{width}.png'))
            page.keyboard.press('Escape')
            expect(viewer).not_to_be_visible()
            expect(cover).to_be_focused()
            assert page.url == reader_url
            page.locator('[data-reading-complete]').scroll_into_view_if_needed()
            page.locator('[data-reading-complete]').click()
            expect(page.locator('[data-reading-status]')).to_have_text('已讀完')
            assert page.locator('.album-related [data-reading-next]').count()==1
            # One-page search captures the reader controls.
            from urllib.parse import urlsplit,parse_qsl
            current=urlsplit(page.url)
            pairs=[(k,v) for k,v in parse_qsl(current.query) if k not in {'cursor','q','resume_page'}]+[('q','80.jpg')]
            page.goto(base+current.path+'?'+urlencode(pairs),wait_until='networkidle')
            if review:page.screenshot(path=str(review/f'reading-{ui}-{width}.png'),full_page=True)
            with page.expect_navigation(wait_until='networkidle'):
                page.locator('[data-reading-next]').click()
            assert 'collection%3Anon-h-all' in page.locator('[data-album-return]').get_attribute('href')
            page.goto(base+'/EAGLE_video/video/?'+urlencode({'ui':ui,'return_to':'/navigator/?'+urlencode({'target':'collection:non-h-all','mode':'non-h','source':'eagle'})}),wait_until='networkidle')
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
