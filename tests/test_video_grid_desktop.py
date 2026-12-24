"""Video grid pagination and the return from a later batch."""

import json
import os
from pathlib import Path
from threading import Thread
from urllib.parse import parse_qs, urlsplit

import pytest
from card_menu_checks import check_card_menu
from werkzeug.serving import make_server

from src.flowinone.catalog.query import CatalogQuery
from src.flowinone.catalog.reading import ReadingService
from src.flowinone.catalog.sync import CatalogSyncService
from test_video_channel import channel_library  # noqa: F401


def assert_equal_video_grid(cards):
    boxes = cards.evaluate_all("""elements => elements.map(card => {
        const {left, top, width, height} = card.getBoundingClientRect();
        const cover = card.querySelector('.gallery-card-media').getBoundingClientRect();
        return {left, top, width, height, coverHeight: cover.height};
    })""")
    for index, card in enumerate(boxes):
        row, column = divmod(index, 5)
        first = boxes[0]
        assert card['height'] == pytest.approx(first['height'], abs=0.1)
        assert card['coverHeight'] == pytest.approx(card['width'] * 9 / 16, abs=0.1)
        assert card['top'] == pytest.approx(first['top'] + row * (first['height'] + 22), abs=0.1)
        assert card['left'] == pytest.approx(first['left'] + column * (first['width'] + 15), abs=0.1)


@pytest.mark.parametrize('channel_library', ['video'], indirect=True)
@pytest.mark.parametrize(('width', 'ui'), [(1280, 'baseline'), (1440, 'workbench')])
@pytest.mark.parametrize('retry', [False, True])
def test_video_grid_replays_loaded_batches(channel_library, width, ui, retry):
    playwright = pytest.importorskip('playwright.sync_api')
    app, database, *_ = channel_library
    sync = CatalogSyncService(database)
    expected = []
    with database.write_transaction() as conn:
        for index in range(50):
            key = f'trail-{index:02d}'
            title = f'Trail lesson {index:02d}'
            if index == 1:
                title += ' — ' + 'A slow walk through the library ' * 6
            expected.append('item-' + sync._upsert(
                conn, identity_key=key, source_kind='local', source_key=key,
                item_type='video', title=title,
                source_path=f'{key}.mp4', detail_uri=f'/video/{key}.mp4',
                thumbnail_ref=None if index == 2 else '/static/collection_general.svg', tags=[('trail', 'user')],
            ))
    query = CatalogQuery.create(channel='video', mode='general', sources=['local'])
    reading = ReadingService(database)
    reading.save(expected[0].removeprefix('item-'), query, position=25, duration=120)
    reading.save(expected[1].removeprefix('item-'), query, position=120, duration=120, completed=True)
    reading.save(expected[18].removeprefix('item-'), query, position=70, duration=120)

    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f'http://127.0.0.1:{server.server_port}'
    try:
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(channel='chrome', headless=True, args=['--disable-smooth-scrolling'])
            page = browser.new_page(viewport={'width': width, 'height': 900})
            attempts = []
            fail_next = True
            hold_batch = False
            held = []

            def reply_to_batch(route):
                nonlocal fail_next
                if fail_next:
                    fail_next = False
                    route.fulfill(status=503, body='Try again')
                else:
                    route.continue_()

            def batch_request(route):
                attempts.append(route.request.url)
                if hold_batch:
                    held.append(route)
                    page.evaluate('window.testPaginationIntercepted = true')
                else:
                    reply_to_batch(route)

            page.route(lambda url: 'cursor=' in url and url.startswith(base + '/navigator/'), batch_request)
            page.route('**/catalog/items/*/video?*', lambda route: route.abort())
            url = f'{base}/navigator/?channel=video&source=local&q=Trail&sort=title&limit=16&ui={ui}&resume_scroll=0'
            page.goto(url, wait_until='domcontentloaded')
            cards = page.locator('.gallery-grid > .gallery-card')
            grid = page.locator('[data-gallery-view]')
            next_link = page.get_by_role('link', name='載入下一批')
            status = page.locator('[data-browse-load-status]')
            expect = playwright.expect

            def load_batch_with_end(expected_status=200):
                nonlocal hold_batch
                expect(grid).not_to_have_attribute('aria-busy', 'true')
                expect(next_link).not_to_be_in_viewport()
                batch_url = next_link.evaluate('(link) => link.href')
                page.evaluate('window.testPaginationIntercepted = false')
                hold_batch = True
                try:
                    with page.expect_request(lambda request: request.url == batch_url) as request:
                        page.keyboard.press('End')
                        # Hold the response so the appended cards can't move the footer before this check.
                        expect(next_link, 'End should scroll to the next-batch link').to_be_in_viewport()
                    assert request.value.headers['x-flowinone-fragment'] == 'gallery'
                    page.wait_for_function('window.testPaginationIntercepted')
                    assert len(held) == 1, 'expected a single intercepted pagination request'
                finally:
                    hold_batch = False
                with page.expect_response(lambda response: response.url == batch_url) as response:
                    reply_to_batch(held.pop())
                assert response.value.status == expected_status

            expect(cards).to_have_count(16)
            expect(cards.first.locator('h3 a')).to_have_css('font-weight', '620')
            expect(grid).to_have_attribute('data-gallery-view', 'grid')
            expect(grid).to_have_attribute('data-gallery-columns', '5')
            expect(grid).to_have_css('column-gap', '15px')
            expect(grid).to_have_css('row-gap', '22px')
            assert_equal_video_grid(cards)
            bar = page.locator('.video-filter-bar')
            assert bar.evaluate("el => el.scrollWidth <= el.clientWidth && getComputedStyle(el).flexWrap === 'nowrap'")
            expect(cards.locator('.reading-resume-link')).to_have_count(0)
            assert json.loads(cards.nth(0).locator('[data-reading-progress]').get_attribute('data-reading-progress'))['position'] == 25
            assert json.loads(cards.nth(1).locator('[data-reading-progress]').get_attribute('data-reading-progress'))['completed'] == 1
            first_cover = cards.nth(0).locator('.gallery-card-media')
            expect(first_cover).to_have_attribute('title', '看到 0:25')
            expect(first_cover).to_have_accessible_description('看到 0:25')
            expect(first_cover.locator('progress')).to_be_visible()
            assert first_cover.locator('progress').evaluate('bar => bar.position') == pytest.approx(25 / 120)
            complete_cover = cards.nth(1).locator('.gallery-card-media')
            expect(complete_cover).to_have_attribute('title', '已看完')
            assert complete_cover.locator('progress').evaluate('bar => bar.position') == 1
            expect(cards.nth(2).locator('progress')).to_have_count(0)
            if review := os.environ.get('FLOWINONE_REVIEW_DIR'):
                page.screenshot(path=str(Path(review) / f'video-gallery-progress-{width}.png'))

            options = page.locator('.video-results-title .catalog-result-options > summary')
            options.click()
            masonry = page.get_by_role('button', name='瀑布流')
            masonry.click()
            expect(masonry).to_have_attribute('aria-pressed', 'true')
            expect(grid).to_have_css('grid-auto-rows', '4px')
            expect(grid).to_have_css('column-gap', '15px')
            expect(grid).to_have_css('row-gap', '9px')
            assert parse_qs(urlsplit(next_link.get_attribute('href')).query)['view'] == ['masonry']
            assert parse_qs(urlsplit(page.locator('[data-context-share-url]').input_value()).query)['view'] == ['masonry']
            one_column = page.get_by_role('button', name='1 欄（連續閱讀）')
            one_column.press('Enter')
            expect(grid).to_have_attribute('data-gallery-view', 'list')
            expect(one_column).to_have_attribute('aria-pressed', 'true')
            expect(masonry).to_be_disabled()
            page.locator('[data-gallery-columns-option="5"]').press('Enter')
            expect(grid).to_have_attribute('data-gallery-view', 'masonry')
            expect(masonry).to_be_enabled()
            grid_option = page.get_by_role('button', name='網格')
            grid_option.press('Enter')
            expect(grid).to_have_attribute('data-gallery-view', 'grid')
            expect(grid).to_have_css('row-gap', '22px')
            page.wait_for_function("!document.querySelector('.gallery-card').style.gridRowEnd")
            assert 'view' not in parse_qs(urlsplit(next_link.get_attribute('href')).query)
            assert_equal_video_grid(cards)

            first = cards.first
            first.hover()
            more = first.locator('.gallery-card-more > summary')
            more.click()
            expect(first.locator('.gallery-card-more-actions')).to_be_visible()
            more.press('Enter')
            expect(first.locator('.gallery-card-more-actions')).to_be_hidden()
            assert not attempts

            load_batch_with_end(expected_status=503)
            expect(status).to_have_text('載入失敗，按「載入下一批」重試。')
            assert len(attempts) == 1
            expect(cards).to_have_count(16)
            next_link.press('Enter')
            expect(cards).to_have_count(32)
            assert_equal_video_grid(cards)
            expect(page.locator('#' + expected[16] + ' .gallery-card-media')).to_be_focused()
            assert len(attempts) == 2
            check_card_menu(page, cards.nth(16))

            load_batch_with_end()
            expect(cards).to_have_count(48)
            assert len(attempts) == 3
            assert cards.evaluate_all('els => els.map(el => el.id)') == expected[:48]

            target = page.locator('#' + expected[18] + ' .gallery-card-media')
            target.scroll_into_view_if_needed()
            offset = target.bounding_box()['y']
            target.press('Enter')
            page.wait_for_url('**/watch/**')
            related_title = page.locator('#related .detail-recommendation h3').first
            expect(related_title).to_have_css('font-weight', '600')
            back = page.get_by_role('link', name='返回影片列表')
            destination = urlsplit(back.get_attribute('href'))
            params = parse_qs(destination.query)
            assert params['source'] == ['local'] and params['q'] == ['Trail'] and params['sort'] == ['title']
            assert 'cursor' not in params and 'resume_scroll' not in params
            assert destination.fragment == expected[18]

            # If a replay request fails, a single manual retry should finish
            # the saved chain and still return to the same card.
            fail_next = retry
            toggle = page.locator('#sidebar-toggle')
            toggle.click()
            expect(page.locator('#app-sidebar')).to_be_visible()
            page.keyboard.press('Escape')
            expect(toggle).to_have_attribute('aria-expanded', 'false')
            expect(back).to_be_visible()
            page.keyboard.press('Escape')
            if retry:
                expect(status).to_have_text('載入失敗，按「載入下一批」重試。')
                next_link.press('Enter')
            expect(cards).to_have_count(48)
            expect(grid).to_have_attribute('data-gallery-view', 'grid')
            expect(target).to_be_focused()
            expect(target).to_have_attribute('title', '看到 1:10')
            expect(target.locator('progress')).to_be_visible()
            page.wait_for_function(
                "([id, y]) => Math.abs(document.getElementById(id).getBoundingClientRect().top - y) < 12",
                arg=[expected[18], offset],
            )
            assert len(attempts) == (6 if retry else 5)
            assert cards.evaluate_all('els => els.map(el => el.id)') == expected[:48]
            assert page.evaluate('document.documentElement.scrollWidth === innerWidth')

            load_batch_with_end()
            expect(cards).to_have_count(50)
            expect(status).to_have_text('已全部載入')
            assert cards.evaluate_all('els => els.map(el => el.id)') == expected

            # Applying a fresh search must not reuse the previous batch chain.
            options.click()
            masonry.press('Enter')
            page.locator('#navigator-q').fill('Trail lesson 00')
            page.locator('#navigator-q').press('Enter')
            expect(cards).to_have_count(1)
            expect(grid).to_have_attribute('data-gallery-view', 'masonry')
            assert parse_qs(urlsplit(page.url).query)['view'] == ['masonry']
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
                thumbnail_ref='/static/collection_general.svg',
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
