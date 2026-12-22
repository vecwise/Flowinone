"""Exercise the desktop album list and its exact related-work filters."""

import json
import os
from io import BytesIO
from pathlib import Path
from threading import Event, Thread
from urllib.parse import parse_qs, urlsplit

import pytest
from card_menu_checks import check_card_menu
from flask import Response
from PIL import Image
from playwright.sync_api import expect, sync_playwright
from sqlalchemy import text
from werkzeug.serving import make_server

from src.flowinone.catalog.classification import ClassificationService
from src.flowinone.catalog.web_metrics import bind_origin
from src.flowinone.resource_library.database import get_resource_database
from test_quick_explore import album_detail_library, album_website_library, albums, open_album_filters


def seed_album_browse(app, book, related):
    db = get_resource_database(Path(app.config['FLOWINONE_RESOURCE_DB_PATH']))
    classification = ClassificationService(db)
    classification.update(book, {'people': ['Shared person', 'Second person']}, tags=['Fixture Press'])
    classification.replace_tags(related[1], ['Fixture Press'])
    classification.update(related[2], {'people': ['Second person']})
    with db.write_transaction() as conn:
        for item, views in ((related[0], 470), (related[1], 1800)):
            origin, url = conn.execute(text('''SELECT o.id, i.original_url FROM catalog_origins o
                JOIN catalog_items i ON i.id=o.catalog_item_id WHERE i.id=:item'''), {'item': item}).one()
            bind_origin(conn, origin, json.dumps({'views': views}), url)


@pytest.mark.parametrize(('width', 'ui'), [(1280, 'workbench'), (1440, 'baseline')])
def test_album_browse_sort_cover_and_related_sections(album_detail_library, width, ui):
    app, _, book, _, related = album_detail_library
    seed_album_browse(app, book, related)
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f'http://127.0.0.1:{server.server_port}'
    listing = f'{base}/navigator/?channel=album&source=eagle&source=bookmarks&tags=outdoors&ui={ui}'
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel='chrome', headless=True)
            page = browser.new_page(viewport={'width': width, 'height': 900})
            page.goto(listing)
            for source in ('eagle', 'bookmarks'):
                title = page.locator(f'.gallery-card[data-card-source="{source}"] h3 a').first
                expect(title).to_have_css('font-weight', '400')
            cover = page.locator(f'#item-{book} .gallery-card-media')
            count = page.locator(f'#album-count-{book}')
            expect(count).to_contain_text('100 張')
            expect(count).to_have_css('font-weight', '400')
            expect(cover).to_be_in_viewport()
            check_card_menu(page, page.locator(f'#item-{book}'))
            open_album_filters(page)
            explore = page.get_by_role('navigation', name='快速探索')
            expect(explore.get_by_role('heading', name='快速探索')).to_be_visible()
            expect(explore.locator('[data-explore-choice="outdoors"]')).to_be_visible()
            bounds = explore.bounding_box()
            assert 0 <= bounds['x'] and bounds['x'] + bounds['width'] <= width
            expect(explore).to_be_in_viewport()

            grid = page.locator('[data-gallery-view]')
            expect(grid).to_have_attribute('data-gallery-view', 'masonry')
            expect(grid).to_have_css('gap', '2px 16px')
            expect(grid).to_have_css('grid-auto-rows', '2px')
            page.locator('.catalog-result-options > summary').click()
            page.get_by_role('button', name='網格', exact=True).click()
            expect(grid).to_have_css('gap', '22px 16px')
            page.locator('.catalog-result-options > summary').click()
            sort = page.get_by_role('combobox', name='結果排序', exact=True)
            expect(sort).to_have_value('daily')
            if review := os.environ.get('FLOWINONE_REVIEW_DIR'):
                page.screenshot(path=str(Path(review) / f'album-index-{width}.png'))
            with page.expect_navigation():
                sort.select_option('website_views')
            expect(sort).to_have_value('website_views')
            expect(page.locator('[data-navigator-item]').first).to_have_attribute('data-navigator-item', related[1])
            values = parse_qs(urlsplit(page.url).query)
            assert values['source'] == ['eagle', 'bookmarks'] and values['tags'] == ['outdoors']
            assert values['sort'] == ['website_views'] and values['view'] == ['grid']
            with page.expect_navigation():
                sort.select_option('recently_added')
            expect(sort).to_have_value('recently_added')
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')

            cover.press('Enter')
            expect(grid).to_have_attribute('data-gallery-view', 'grid')
            page.get_by_role('button', name='瀑布流').press('Enter')
            expect(grid).to_have_attribute('data-gallery-view', 'masonry')
            page.get_by_role('link', name='接著看 ↓').click()
            people = page.locator('[data-related-section="people"]')
            publisher = page.locator('[data-related-section="publisher"]')
            expect(people.locator('[data-related-album]')).to_have_count(2)
            for title in page.locator('.album-recommendation strong').all():
                expect(title).to_have_css('font-weight', '400')
            expect(publisher).to_have_count(0)
            expect(page.locator(f'[data-related-album="{book}"]')).to_have_count(0)
            expect(page.locator(f'.album-related > div > ul [data-related-album="{related[1]}"]')).to_be_visible()
            if review:
                page.screenshot(path=str(Path(review) / f'album-related-{width}.png'))
            detail_url = page.url
            for section, label, condition, match in (
                (people, 'Shared person', 'people=Shared person', related[0]),
                (people, 'Second person', 'people=Second person', related[2]),
            ):
                section.get_by_role('link', name=f'查看全部 · {label}').press('Enter')
                result_url = urlsplit(page.url)
                params = parse_qs(result_url.query)
                assert result_url.path == '/navigator/'
                assert params['channel'] == ['album'] and params['mode'] == ['general']
                assert params['source'] == ['eagle', 'bookmarks'] and params['ui'] == [ui]
                assert params['attribute'] == [condition]
                expect(page.locator('[data-navigator-item]')).to_have_count(2)
                expect(page.locator(f'#item-{match}')).to_have_count(1)
                page.goto(detail_url)
            browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=3)


@pytest.mark.parametrize(('width', 'ui'), [(1280, 'workbench'), (1440, 'baseline')])
def test_album_face_group_chip_browses_only_group_albums(album_detail_library, width, ui):
    app, _, book, member, _ = album_detail_library
    db = get_resource_database(Path(app.config['FLOWINONE_RESOURCE_DB_PATH']))
    group = 'a' * 32
    with db.write_transaction() as conn:
        signature = conn.execute(text("SELECT source_signature FROM catalog_sync_state WHERE source_kind='eagle'")).scalar()
        peer = conn.execute(text("SELECT id FROM catalog_items WHERE item_type='album' AND title='另一章'")).scalar()
        conn.execute(text("""INSERT INTO catalog_album_face_profiles
            (album_id,library,group_id,status,scanned,usable,dominant,errors)
            VALUES (:album,:library,:group,'grouped',3,3,3,0)"""),
            [{'album': album, 'library': signature, 'group': group} for album in (book, peer)])
        conn.execute(text("""INSERT INTO album_face_crops
            SELECT :book,source_key,80,35,25,3 FROM catalog_origins
            WHERE catalog_item_id=:member AND source_kind='eagle'"""), {'book': book, 'member': member})
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f'http://127.0.0.1:{server.server_port}'
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel='chrome', headless=True)
            page = browser.new_page(viewport={'width': width, 'height': 900})
            page.goto(f'{base}/albums/{book}/?source=eagle&mode=general&ui={ui}')
            expect(page.locator('.album-metadata').get_by_text('Fixture Press')).to_be_visible()
            expect(page.locator('.album-heading .classification-editor, .album-info summary')).to_have_count(0)
            expect(page.locator('[data-album-layout]')).to_have_attribute('data-album-layout', 'pin')
            expect(page.get_by_role('button', name='畫板', exact=True)).to_have_attribute('aria-pressed', 'true')
            chip = page.get_by_role('link', name='同群相簿 2 本')
            portrait = chip.locator('.portrait')
            expect(portrait.locator('img')).to_have_attribute('src', '/static/default_thumbnail.svg?page=1')
            portrait.locator('img').evaluate('image => image.decode()')
            for layout in ('watch', 'pin', 'compact'):
                page.locator(f'[data-layout-choice="{layout}"]').click()
                expect(page.locator('[data-album-layout]')).to_have_attribute('data-album-layout', layout)
                expect(portrait).to_have_css('border-radius', '50%')
                expect(portrait.locator('img')).to_have_css('object-position', '35% 25%')
                expect(page.locator('.album-metadata').get_by_text('Fixture Press')).to_be_visible()
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            page.reload()
            expect(page.locator('[data-album-layout]')).to_have_attribute('data-album-layout', 'compact')
            with page.expect_navigation():
                if width == 1280:
                    portrait.click()
                else:
                    chip.press('Enter')
            target = parse_qs(urlsplit(page.url).query)
            assert target['source'] == ['eagle'] and target['mode'] == ['general']
            assert target['target'] == [f'face_group:{group}']
            expect(page.locator('[data-navigator-item]')).to_have_count(2)
            expect(page.locator(f'#item-{book}')).to_have_count(1)
            expect(page.locator(f'#item-{peer}')).to_have_count(1)
            page.locator(f'#item-{peer} .gallery-card-media').click()
            expect(chip).to_be_visible()
            expect(portrait.locator('img')).to_have_attribute('src', '/static/default_thumbnail.svg?page=1')
            browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=3)


@pytest.mark.parametrize(('width', 'ui'), [(1280, 'workbench'), (1440, 'baseline')])
def test_album_first_masonry_click_keeps_covers_separate(albums, width, ui):
    app, _, db, sync, *_ = albums
    with db.write_transaction() as conn:
        for index in range(36):
            key = f'cover-{index}'
            sync._upsert(conn, identity_key=key, source_kind='local', source_key=key,
                         item_type='album', title=key,
                         thumbnail_ref=f'/fixture/{index % 3}.jpg')
    # Send JPEG dimensions before the load event, as on a slow connection.
    send_headers, finish = Event(), Event()

    @app.get('/fixture/<int:index>.jpg')
    def fixture_cover(index):
        buffer = BytesIO()
        Image.new('RGB', (300, 380 + index * 60), 'teal').save(buffer, 'JPEG')
        data = buffer.getvalue()

        def stream():
            send_headers.wait(15)
            yield data[:1500]
            finish.wait(15)
            yield data[1500:]

        return Response(stream(), mimetype='image/jpeg')

    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel='chrome', headless=True)
            page = browser.new_page(viewport={'width': width, 'height': 900})
            page.goto(f'http://127.0.0.1:{server.server_port}/navigator/?channel=album&mode=general&source=local&ui={ui}',
                      wait_until='domcontentloaded')
            grid = page.locator('.album-browse .gallery-grid')
            expect(grid.locator('.gallery-card')).to_have_count(36)
            page.locator('.catalog-result-options > summary').click()
            page.get_by_role('button', name='網格', exact=True).click()
            expect(grid).to_have_css('row-gap', '22px')
            grid.evaluate("""grid => {
                const cards = [...grid.querySelectorAll('.gallery-card')];
                window.overlaps = [];
                window.checkPositions = () => {
                    const bottoms = new Map();
                    for (const card of cards) {
                        const {x, top, bottom} = card.getBoundingClientRect();
                        if (top < bottoms.get(x)) window.overlaps.push([top, bottoms.get(x)]);
                        bottoms.set(x, bottom);
                    }
                    return bottoms.size;
                };
                const observer = new ResizeObserver(window.checkPositions);
                cards.forEach(card => observer.observe(card));
            }""")
            page.get_by_role('button', name='瀑布流', exact=True).click()
            expect(grid).to_have_css('grid-auto-rows', '2px')
            page.locator('.catalog-result-options > summary').click()
            send_headers.set()
            covers = grid.locator('.gallery-card-media img')
            expect(covers.first).to_have_js_property('naturalWidth', 300)
            page.evaluate('new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))')
            finish.set()
            covers.evaluate_all('images => Promise.all(images.map(img => { img.loading = "eager"; return img.decode(); }))')
            assert page.evaluate('window.checkPositions()') == (5 if width == 1280 else 6)
            assert not page.evaluate('window.overlaps')
            browser.close()
    finally:
        send_headers.set()
        finish.set()
        server.shutdown()
        thread.join(timeout=3)
        server.server_close()


@pytest.mark.parametrize(('width', 'ui'), [(1280, 'workbench'), (1440, 'baseline')])
def test_first_masonry_switch_with_loaded_covers_and_changing_tracks(albums, monkeypatch, width, ui):
    """A grid spacing change alone does not resize the individual cards."""
    from test_eagle_albums import album

    app, _, db, sync, catalog, _, _, items, *_ = albums
    book = album(catalog)['id']
    with db.write_transaction() as conn:
        for index in range(36):
            key = f'cached-{index}'
            sync._upsert(conn, identity_key=key, source_kind='local', source_key=key,
                         item_type='album', title=key * 5, thumbnail_ref=f'/poster/{index % 3}.jpg')
        for index in range(16):
            key = f'video-{index}'
            sync._upsert(conn, identity_key=key, source_kind='local', source_key=key,
                         item_type='video', title=key, source_path=f'{key}.mp4',
                         detail_uri=f'/video/{key}.mp4', thumbnail_ref=f'/poster/{index % 3}.jpg')

    @app.get('/poster/<int:index>.jpg')
    def poster(index):
        buffer = BytesIO()
        Image.new('RGB', (300, 380 + index * 60), ['teal', 'peru', 'steelblue'][index]).save(buffer, 'JPEG')
        return Response(buffer.getvalue(), mimetype='image/jpeg')

    def folder(key, offset, limit):
        return {'name': key, 'category': 'folder'}, [
            dict(row, thumbnail_route=f'/poster/{i % 3}.jpg') for i, row in enumerate(items[:16])]

    monkeypatch.setattr('src.flowinone.web.eagle.get_eagle_images_by_folderid', folder)
    monkeypatch.setattr('src.flowinone.web.eagle.get_subfolders_info', lambda _: [])
    listing = '/navigator/?channel=album&limit=18'
    paths = [listing, '/navigator/?scope=all', '/navigator/?channel=video',
             f'/albums/{book}/?source=eagle', '/EAGLE_folder/work/?source=eagle']
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel='chrome')
            page = browser.new_page(viewport={'width': width, 'height': 900}, color_scheme='dark')
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            for path in paths:
                page.goto(f'http://127.0.0.1:{server.server_port}{path}&mode=general&view=grid&ui={ui}')
                grid = page.locator('[data-gallery-view]')
                expect(grid).to_have_attribute('data-gallery-view', 'grid')
                grid.locator('.gallery-card-media img').evaluate_all(
                    'imgs => Promise.all(imgs.map(img => { img.loading = "eager"; return img.decode(); }))')
                button = page.locator('[data-gallery-view-option=masonry]')
                if not button.is_visible():
                    page.locator('.catalog-result-options > summary').click()
                # Model a delayed row gap while keeping image/card sizes constant.
                grid.evaluate("""grid => {
                    grid.style.transition = 'row-gap 180ms linear';
                    window.intersections = [];
                    window.layoutErrors = [];
                    window.addEventListener("error", event => layoutErrors.push(event.message));
                    window.measure = () => {
                        const bottoms = new Map();
                        for (const card of grid.children) {
                            const {x, top, bottom} = card.getBoundingClientRect();
                            if (top < bottoms.get(x)) intersections.push([top, bottoms.get(x)]);
                            bottoms.set(x, Math.max(bottom, card.querySelector('.gallery-card-media').getBoundingClientRect().bottom));
                        }
                        return bottoms.size;
                    };
                    document.addEventListener('flowinone:view-changed', () => {
                        window.sampled = new Promise(resolve => {
                            const end = performance.now() + 250;
                            function sample() {
                                measure();
                                if (performance.now() < end) requestAnimationFrame(sample);
                                else resolve();
                            }
                            requestAnimationFrame(sample);
                        });
                    }, {once: true});
                }""")
                button.click()
                expect(grid).to_have_attribute('data-gallery-view', 'masonry')
                page.evaluate('window.sampled')
                columns = page.evaluate('measure()')
                assert 1 < columns < grid.locator('.gallery-card').count(), path
                assert not page.evaluate('intersections.slice(0, 3)'), path
                if path == listing:
                    assert columns == (5 if width == 1280 else 6)
                    page.locator('.catalog-result-options > summary').click()
                    if review := os.environ.get('FLOWINONE_REVIEW_DIR'):
                        page.screenshot(path=str(Path(review) / f'first-masonry-{width}.png'))
                    page.locator('[data-browse-next]').click()
                    expect(grid.locator('.gallery-card')).to_have_count(36)
                    grid.locator('.gallery-card-media img').evaluate_all(
                        'imgs => Promise.all(imgs.map(img => { img.loading = "eager"; return img.decode(); }))')
                    assert page.evaluate('measure()') == columns
                    page.locator('.catalog-result-options > summary').click()
                    page.locator('[data-gallery-columns-option="4"]').click()
                    expect(grid).to_have_attribute('data-gallery-columns', '4')
                    assert page.evaluate('new Promise(r => requestAnimationFrame(() => r(measure())))') == 4
                    assert not page.evaluate('intersections.slice(0, 3)'), path
                # A later stylesheet can change the track pitch without any new image load.
                grid.evaluate("""async grid => {
                    grid.style.transition = 'none';
                    grid.style.rowGap = '1px';
                    for (let i = 0; i < 3; i++) await new Promise(requestAnimationFrame);
                    measure();
                }""")
                assert not page.evaluate('intersections.slice(0, 3)'), path
                assert not page.evaluate("layoutErrors"), path
            assert not errors
            browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=3)
        server.server_close()
