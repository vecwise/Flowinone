"""Video grid pagination and the return from a later batch."""

from threading import Thread
from urllib.parse import parse_qs, urlsplit

import pytest
from werkzeug.serving import make_server

from src.flowinone.catalog.sync import CatalogSyncService
from test_video_channel import channel_library  # noqa: F401


@pytest.mark.parametrize('channel_library', ['video'], indirect=True)
@pytest.mark.parametrize(('width', 'ui'), [(1280, 'baseline'), (1440, 'workbench')])
def test_video_grid_replays_loaded_batches(channel_library, width, ui):
    playwright = pytest.importorskip('playwright.sync_api')
    app, database, *_ = channel_library
    sync = CatalogSyncService(database)
    expected = []
    with database.write_transaction() as conn:
        for index in range(38):
            key = f'trail-{index:02d}'
            expected.append('item-' + sync._upsert(
                conn, identity_key=key, source_kind='local', source_key=key,
                item_type='video', title=f'Trail lesson {index:02d}',
                source_path=f'{key}.mp4', detail_uri=f'/video/{key}.mp4',
                thumbnail_ref='/static/collection_non_h.svg', tags=[('trail', 'user')],
            ))

    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f'http://127.0.0.1:{server.server_port}'
    try:
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(channel='chrome', headless=True)
            page = browser.new_page(viewport={'width': width, 'height': 900})
            attempts = []
            fail_next = True

            def batch_request(route):
                nonlocal fail_next
                attempts.append(route.request.url)
                if fail_next:
                    fail_next = False
                    route.fulfill(status=503, body='Try again')
                else:
                    route.continue_()

            page.route(lambda url: 'cursor=' in url and url.startswith(base + '/navigator/'), batch_request)
            page.route('**/catalog/items/*/video?*', lambda route: route.abort())
            url = f'{base}/navigator/?channel=video&source=local&q=Trail&sort=title&limit=12&ui={ui}&resume_scroll=0'
            page.goto(url, wait_until='domcontentloaded')
            cards = page.locator('.gallery-grid > .gallery-card')
            grid = page.locator('[data-gallery-view]')
            next_link = page.get_by_role('link', name='載入下一批')
            status = page.locator('[data-browse-load-status]')
            expect = playwright.expect
            expect(cards).to_have_count(12)
            expect(grid).to_have_attribute('data-gallery-view', 'grid')
            assert not attempts

            page.keyboard.press('End')
            expect(status).to_have_text('載入失敗，按「載入下一批」重試。')
            assert len(attempts) == 1
            expect(cards).to_have_count(12)
            next_link.press('Enter')
            expect(cards).to_have_count(24)
            expect(page.locator('#' + expected[12] + ' .gallery-card-media')).to_be_focused()
            assert len(attempts) == 2

            page.keyboard.press('End')
            expect(cards).to_have_count(36)
            assert len(attempts) == 3
            assert cards.evaluate_all('els => els.map(el => el.id)') == expected[:36]

            target = page.locator('#' + expected[18] + ' .gallery-card-media')
            target.scroll_into_view_if_needed()
            offset = target.bounding_box()['y']
            target.press('Enter')
            page.wait_for_url('**/watch/**')
            back = page.get_by_role('link', name='返回影片列表')
            destination = urlsplit(back.get_attribute('href'))
            params = parse_qs(destination.query)
            assert params['source'] == ['local'] and params['q'] == ['Trail'] and params['sort'] == ['title']
            assert 'cursor' not in params and 'resume_scroll' not in params
            assert destination.fragment == expected[18]

            # If a replay request fails, a single manual retry should finish
            # the saved chain and still return to the same card.
            fail_next = width == 1280
            back.click()
            if width == 1280:
                expect(status).to_have_text('載入失敗，按「載入下一批」重試。')
                next_link.press('Enter')
            expect(cards).to_have_count(36)
            expect(grid).to_have_attribute('data-gallery-view', 'grid')
            expect(target).to_be_focused()
            page.wait_for_function(
                "([id, y]) => Math.abs(document.getElementById(id).getBoundingClientRect().top - y) < 12",
                arg=[expected[18], offset],
            )
            assert len(attempts) == (6 if width == 1280 else 5)
            assert cards.evaluate_all('els => els.map(el => el.id)') == expected[:36]
            assert page.evaluate('document.documentElement.scrollWidth === innerWidth')

            page.keyboard.press('End')
            expect(cards).to_have_count(38)
            expect(status).to_have_text('已全部載入')
            assert cards.evaluate_all('els => els.map(el => el.id)') == expected

            # Applying a fresh search must not reuse the previous batch chain.
            page.locator('#navigator-q').fill('Trail lesson 00')
            page.locator('#navigator-q').press('Enter')
            expect(cards).to_have_count(1)
            expect(next_link).to_have_count(0)
            browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=3)
