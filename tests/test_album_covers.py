"""Exercise album cover selection through the reader, Catalog, and Eagle sync."""

import os
from pathlib import Path
from threading import Thread
from urllib.parse import urljoin

from bs4 import BeautifulSoup
from PIL import Image
import pytest
from playwright.sync_api import expect, sync_playwright
from werkzeug.serving import make_server

from src.file_handler.paths import DEFAULT_THUMBNAIL_ROUTE, _build_thumbnail_route
from src.flowinone.catalog.albums import set_album_cover
from src.flowinone.catalog.eagle_library import EagleLibraryService
from src.flowinone.catalog.reading import ReadingService
from src.flowinone.catalog.watch import CatalogSourceWatcher, _eagle_signature
from src.flowinone.resource_library.jobs import JobQueue
from src.flowinone.resource_library.worker import ResourceWorker
from test_eagle_albums import album, albums


def _eagle_cover_image(source, items, tmp_path, monkeypatch, page):
    root = tmp_path / 'Fixture.library'
    source['path'] = str(root)
    monkeypatch.setattr('src.file_handler.eagle_integration._get_eagle_library_path', lambda: str(root))
    key = f'page-{page}'
    path = root / 'images' / f'{key}.info' / f'{page} %20 #+.jpg'
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new('RGB', (40, 60), 'navy').save(path)
    reference = _build_thumbnail_route(path)
    item = next(row for row in items if row['id'] == key)
    item.update(thumbnail_route=reference, modified_at='2')
    return path, reference


def test_manual_album_cover_survives_sync_and_falls_back_after_member_removal(albums, tmp_path, monkeypatch):
    _, client, db, sync, catalog, source, folders, items, *_ = albums
    _eagle_cover_image(source, items, tmp_path, monkeypatch, 4)
    _, eagle_ref = _eagle_cover_image(source, items, tmp_path, monkeypatch, 5)
    book = album(catalog)['id']
    reading = ReadingService(db)
    cover = reading.for_origin('eagle', 'page-2')
    other = reading.for_origin('eagle', 'child-page')
    video = reading.for_origin('eagle', 'video')
    detail = f'/albums/{book}/?source=eagle&mode=general'
    soup = BeautifulSoup(client.get(detail).data, 'html.parser')
    form = soup.select_one(f'[data-album-cover-form="{cover}"]')
    token = form.select_one('[name=csrf_token]')['value']
    action = form['action']
    headers = {'Accept': 'application/json'}

    def change(member_id):
        return client.post(action, data={'csrf_token': token, 'cover_item_id': member_id}, headers=headers)

    def assert_cover(page, manual=None, reference=None):
        item = catalog.get(book)
        listed = BeautifulSoup(client.get('/navigator/?channel=album&source=eagle&mode=general').data,
                               'html.parser').select_one(f'#item-{book} .gallery-card-media img')
        expected = reference or f'{DEFAULT_THUMBNAIL_ROUTE}?page={page}'
        assert item['thumbnail_ref'] == expected
        assert listed['src'] == (f'{expected}?fallback=album' if reference else expected)
        assert item['metadata']['cover_item_id'] == reading.for_origin('eagle', f'page-{page}')
        assert item['metadata'].get('manual_cover_item_id') == manual

    assert_cover(1)
    assert client.post(action, data={'cover_item_id': cover}, headers=headers).status_code == 403
    assert change(other).status_code == 400
    assert change(video).status_code == 400
    assert change(cover).json == {'cover_item_id': cover}
    assert_cover(2, cover)

    # The source-folder cover can change without replacing the album override.
    folders['work']['cover_id'] = 'page-4'
    for full_rescan in (False, True):
        assert sync.sync(['eagle'], full_rescan=full_rescan)['eagle']['status'] == 'complete'
        assert_cover(2, cover)

    # The default is refreshed while the manual choice is still active.
    folders['work']['cover_id'] = 'page-5'
    items[:] = [item for item in items if item['id'] != 'page-1']
    items_by_id = {item['id']: item for item in items}
    items_by_id['page-3'].update(name='0.jpg', modified_at='2')
    assert sync.sync(['eagle'])['eagle']['status'] == 'complete'
    assert_cover(2, cover)
    assert change('').json == {'cover_item_id': None}
    assert_cover(5, reference=eagle_ref)

    assert change(cover).status_code == 200
    items_by_id['page-2'].update(folders=['child'], modified_at='2')
    assert sync.sync(['eagle'])['eagle']['status'] == 'complete'
    assert_cover(5, reference=eagle_ref)
    assert change(cover).status_code == 400

    del folders['work']['cover_id']
    assert sync.sync(['eagle'])['eagle']['status'] == 'complete'
    assert_cover(3)


def test_eagle_album_cover_uses_an_available_file_from_the_library(albums, tmp_path, monkeypatch):
    _, client, _, sync, catalog, source, folders, items, *_ = albums
    path, reference = _eagle_cover_image(source, items, tmp_path, monkeypatch, 4)
    image_bytes = path.read_bytes()
    book = album(catalog)['id']
    folders['work']['cover_id'] = 'page-4'
    # Eagle can retain a cover reference after the item leaves the folder.
    next(row for row in items if row['id'] == 'page-4')['folders'] = ['child']

    def sync_cover(expected):
        assert sync.sync(['eagle'])['eagle']['status'] == 'complete'
        result = catalog.get(book)
        assert result['thumbnail_ref'] == expected
        assert result['metadata']['image_count'] == 99

    fallback = f'{DEFAULT_THUMBNAIL_ROUTE}?page=1'
    sync_cover(reference)
    assert client.get(f'{reference}?fallback=album').data == image_bytes
    path.unlink()
    sync_cover(fallback)
    path.write_bytes(b'not an image')
    sync_cover(fallback)
    path.write_bytes(image_bytes)
    sync_cover(reference)
    items[:] = [item for item in items if item['id'] != 'page-4']
    sync_cover(fallback)


@pytest.mark.parametrize('change', ['unchanged', 'before_enable', 'startup_pending', 'startup_completed'])
def test_first_cover_observation_uses_completed_sync(albums, monkeypatch, change):
    _, _, db, sync, _, source, folders, *_ = albums
    source['folder_covers'] = {'work': 'page-1'}
    folders['work']['cover_id'] = 'page-1'
    monkeypatch.setattr('src.flowinone.catalog.watch.get_eagle_catalog_source', lambda **_: dict(source))
    assert sync.sync(['eagle'])['eagle']['status'] == 'complete'
    queue = JobQueue(db)
    watcher = CatalogSourceWatcher(db, signatures={'eagle': _eagle_signature}, debounce_seconds=0)
    if change != 'unchanged':
        source['folder_covers']['work'] = folders['work']['cover_id'] = 'page-2'
    if change.startswith('startup'):
        assert EagleLibraryService(db).check_startup()
        startup, = queue.list_active('catalog_sync')
    watcher.set_enabled(True)
    if change == 'startup_completed':
        watcher.debounce_seconds = 60
        assert watcher.process_once()['sources']['eagle']['state'] == 'changed'
        assert ResourceWorker(db).run_until_idle(max_jobs=1) == 1
        assert queue.get(startup['id'])['status'] == 'complete'
        watcher.debounce_seconds = 0
    state = watcher.process_once()['sources']['eagle']
    if change in ('unchanged', 'startup_completed'):
        assert state['state'] == 'watching'
        assert not queue.list_active('catalog_sync')
    else:
        assert state['state'] == 'queued'
        job, = queue.list_active('catalog_sync')
        assert job['id'] == state['job_id']
        if change == 'startup_pending':
            assert job['id'] == startup['id']


def test_eagle_watcher_updates_the_automatic_cover_without_a_library_version(albums, tmp_path, monkeypatch):
    _, _, db, sync, catalog, source, folders, items, *_ = albums
    _, first_ref = _eagle_cover_image(source, items, tmp_path, monkeypatch, 4)
    _, second_ref = _eagle_cover_image(source, items, tmp_path, monkeypatch, 5)
    source.pop('version')
    assert sync.sync(['eagle'])['eagle']['status'] == 'complete'
    book = album(catalog)['id']
    manual = ReadingService(db).for_origin('eagle', 'page-2')
    fallback = f'{DEFAULT_THUMBNAIL_ROUTE}?page=1'
    manual_ref = f'{DEFAULT_THUMBNAIL_ROUTE}?page=2'
    assert catalog.get(book)['thumbnail_ref'] == fallback

    def library_info(*, force=False):
        assert force
        return {'status': 'success', 'data': {'id': source['identity'], 'folders': [
            {'id': 'parent', 'children': [{'id': 'work', 'coverId': folders['work'].get('cover_id')}]},
        ]}}

    monkeypatch.setattr('src.file_handler.eagle_integration._get_eagle_library_info', library_info)
    watcher = CatalogSourceWatcher(db, signatures={'eagle': _eagle_signature}, debounce_seconds=0)
    queue = JobQueue(db)
    worker = ResourceWorker(db)

    def run_queued_sync():
        state = watcher.process_once()['sources']['eagle']
        assert state['state'] == 'queued'
        job = queue.get(state['job_id'])
        assert job['payload'] == {'sources': ['eagle'], 'full_rescan': False, 'trigger': 'source_watcher',
                                  'source_signature': state['signature']}
        assert worker.run_until_idle(max_jobs=1) == 1
        assert watcher.process_once()['sources']['eagle']['state'] == 'complete'
        assert 'pending' not in queue.counts()
        return job['id']

    # Catch a cover change made before the upgraded watcher had a baseline.
    folders['work']['cover_id'] = 'page-4'
    assert watcher.process_once()['sources']['eagle'] == {}
    watcher.set_enabled(True)
    first_job = run_queued_sync()
    assert catalog.get(book)['thumbnail_ref'] == first_ref

    set_album_cover(db, book, manual)
    folders['work']['cover_id'] = 'page-5'
    assert run_queued_sync() != first_job
    item = catalog.get(book)
    assert item['thumbnail_ref'] == manual_ref
    assert item['metadata']['automatic_cover']['thumbnail_ref'] == second_ref

    folders['work']['cover_id'] = 'page-4'
    assert run_queued_sync() == first_job
    assert catalog.get(book)['thumbnail_ref'] == manual_ref
    set_album_cover(db, book, None)
    assert catalog.get(book)['thumbnail_ref'] == first_ref

    del folders['work']['cover_id']
    run_queued_sync()
    assert catalog.get(book)['thumbnail_ref'] == fallback


@pytest.mark.parametrize(('width', 'ui', 'view'), [(1280, 'workbench', 'grid'), (1440, 'baseline', 'list')])
def test_album_cover_menu_preserves_reading_position(albums, tmp_path, monkeypatch, width, ui, view):
    app, _, db, sync, catalog, source, folders, items, *_ = albums
    _, eagle_ref = _eagle_cover_image(source, items, tmp_path, monkeypatch, 4)
    folders['work']['cover_id'] = 'page-4'
    assert sync.sync(['eagle'])['eagle']['status'] == 'complete'
    book = album(catalog)['id']
    reading = ReadingService(db)
    first_page, second_page = (49, 50) if view == 'grid' else (21, 22)
    first = reading.for_origin('eagle', f'page-{first_page}')
    second = reading.for_origin('eagle', f'page-{second_page}')
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    listing = f'http://127.0.0.1:{server.server_port}/navigator/?channel=album&source=eagle&mode=general&ui={ui}'
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel='chrome', headless=True)
            page = browser.new_page(viewport={'width': width, 'height': 900})
            page.route('**/catalog/items/*/image?**', lambda route: route.fulfill(
                path=Path(__file__).resolve().parents[1] / 'static/default_thumbnail.svg', content_type='image/svg+xml'))
            page.goto(listing)
            linkage = page.locator(f'#item-{book} .gallery-card-media')
            expect(linkage.locator('img')).to_have_attribute('src', f'{eagle_ref}?fallback=album')
            page.goto(urljoin(listing, linkage.get_attribute('href')) + f'&view={view}')
            expect(page.locator('.album-page .media-gallery .gallery-grid')).to_have_attribute('data-gallery-view', view)
            if view == 'grid':
                page.get_by_role('link', name='載入下一批').click()
            detail_url = page.url

            def choose(member):
                card = page.locator(f'#item-{member}')
                menu = card.locator('.gallery-card-more > summary')
                menu.scroll_into_view_if_needed()
                if view == 'grid':
                    card.hover(position={'x': 20, 'y': 25})
                    menu.click()
                else:
                    menu.focus()
                    page.keyboard.press('Enter')
                choice = card.locator('[data-album-cover-form] button')
                expect(choice).to_have_text('設為圖集封面')
                choice.scroll_into_view_if_needed()
                if review := os.environ.get('FLOWINONE_REVIEW_DIR'):
                    page.screenshot(path=str(Path(review) / f'album-cover-menu-{width}.png'), animations='disabled')
                scroll = page.evaluate('scrollY')
                assert scroll > 0
                if view == 'grid':
                    choice.click()
                else:
                    page.keyboard.press('Tab')
                    expect(choice).to_be_focused()
                    page.keyboard.press('Space')
                expect(choice).to_have_text('目前封面')
                expect(choice).to_have_attribute('aria-disabled', 'true')
                expect(card.get_by_role('status').filter(has_text='圖集封面已更新。')).to_be_visible()
                assert page.url == detail_url
                assert abs(page.evaluate('scrollY') - scroll) <= 1

            choose(first)
            choose(second)
            page.get_by_role('link', name='← 返回列表').click()
            expect(linkage.locator('img')).to_have_attribute('src', f'/static/default_thumbnail.svg?page={second_page}')

            page.goto(detail_url)
            reset = page.get_by_role('button', name='恢復自動封面')
            if view == 'grid':
                reset.click()
            else:
                reset.press('Enter')
            expect(reset).to_have_attribute('aria-disabled', 'true')
            expect(page.get_by_role('status').filter(has_text='已恢復自動封面。')).to_be_visible()
            page.get_by_role('link', name='← 返回列表').click()
            expect(linkage.locator('img')).to_have_attribute('src', f'{eagle_ref}?fallback=album')
            page.goto(detail_url)
            page.get_by_role('button', name='從第一張看').click()
            viewer = page.get_by_role('dialog', name='圖片檢視器')
            menu = viewer.locator('.gallery-card-more')
            expect(viewer.locator('[data-gallery-image-position]')).to_have_text('第 1／100 張')
            expect(menu.locator('summary')).to_be_visible()
            menu.locator('summary').click()
            expect(menu.get_by_role('button', name='設為圖集封面')).to_be_visible()
            page.keyboard.press('ArrowRight')
            expect(viewer.locator('[data-gallery-image-position]')).to_have_text('第 2／100 張')
            expect(menu).not_to_have_attribute('open', '')
            menu.locator('summary').press('Enter')
            menu.get_by_role('button', name='設為圖集封面').click()
            expect(menu.get_by_role('button', name='目前封面')).to_be_disabled()
            expect(menu.get_by_role('status')).to_have_text('圖集封面已更新。')
            expect(viewer.locator('[data-gallery-image-position]')).to_have_text('第 2／100 張')
            page.keyboard.press('Escape')
            expect(viewer).to_be_visible()
            page.keyboard.press('Escape')
            expect(viewer).to_be_hidden()
            page.goto(listing)
            expect(linkage.locator('img')).to_have_attribute('src', '/static/default_thumbnail.svg?page=2')
            page.goto(detail_url)
            card_menu = page.locator(f"#item-{reading.for_origin('eagle', 'page-2')} .gallery-card-more")
            expect(card_menu).to_have_css('opacity', '1')
            expect(card_menu.locator('..')).to_have_css('opacity', '1')
            browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=3)
