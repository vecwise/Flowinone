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


@pytest.mark.parametrize('channel_library', ['video'], indirect=True)
@pytest.mark.parametrize('width', [1280, 1440])
def test_manual_grid_prefetch_stays_in_one_scope(channel_library, width):
    playwright = pytest.importorskip('playwright.sync_api')
    app, database, *_ = channel_library
    sync = CatalogSyncService(database)
    with database.write_transaction() as conn:
        for index in range(54):
            key = f'prefetch-{index:02d}'
            sync._upsert(
                conn, identity_key=key, source_kind='local', source_key=key,
                item_type='image', title=f'Prefetch fixture {index:02d}',
                source_path=f'{key}.jpg', detail_uri=f'/image/{key}.jpg',
                thumbnail_ref='/static/collection_non_h.svg',
                metadata={'width': 320, 'height': 380},
            )

    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f'http://127.0.0.1:{server.server_port}'
    try:
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(channel='chrome', headless=True)
            page = browser.new_page(viewport={'width': width, 'height': 900})
            pending = []
            page.route(
                lambda url: 'cursor=' in url and url.startswith(base + '/navigator/'),
                lambda route: pending.append(route),
            )
            page.goto(base + '/navigator/?source=local&q=Prefetch+fixture&sort=title&limit=24', wait_until='domcontentloaded')
            cards = page.locator('.gallery-grid > .gallery-card')
            next_link = page.get_by_role('link', name='載入下一批')
            status = page.locator('[data-browse-load-status]')
            expect = playwright.expect
            expect(cards).to_have_count(24)
            assert not pending

            def approach_footer():
                page.evaluate("""() => {
                    const link = document.querySelector('[data-browse-next]');
                    scrollTo(0, scrollY + link.getBoundingClientRect().top - innerHeight - 250);
                }""")
                page.mouse.wheel(0, 50)

            with page.expect_request(lambda request: 'cursor=' in request.url) as first:
                approach_footer()
            expect(cards).to_have_count(24)
            expect(status).to_have_text('')
            assert first.value.headers['x-flowinone-fragment'] == 'gallery'
            first_url = first.value.url
            if width == 1440:
                pending[0].fulfill(status=503, body='Try again')
                with page.expect_request(lambda request: request.url == first_url):
                    next_link.press('Enter')
            else:
                next_link.press('Enter')
            expected_requests = 2 if width == 1440 else 1
            expect(status).to_have_text('載入中…')
            page.wait_for_function('document.querySelector(".gallery-grid").getAttribute("aria-busy") === "true"')
            assert len(pending) == expected_requests
            with page.expect_request(lambda request: 'cursor=' in request.url and request.url != first_url) as second:
                pending[-1].continue_()
                expect(cards).to_have_count(48)
                approach_footer()
            assert sum(route.request.url == first_url for route in pending) == expected_requests
            assert cards.nth(24).get_attribute('data-name') == 'prefetch fixture 24'

            expect(cards).to_have_count(48)
            with page.expect_event('requestfailed', predicate=lambda request: request.url == second.value.url):
                page.locator('#navigator-q').fill('Prefetch fixture 00')
                page.locator('#navigator-q').press('Enter')
            expect(cards).to_have_count(1)
            expect(next_link).to_have_count(0)
            page.unroute_all(behavior='ignoreErrors')
            browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=3)
