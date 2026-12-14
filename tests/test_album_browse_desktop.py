"""Exercise the desktop album list and its exact related-work filters."""

import json
import os
from pathlib import Path
from threading import Thread
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import expect, sync_playwright
from sqlalchemy import text
from werkzeug.serving import make_server

from src.flowinone.catalog.classification import ClassificationService
from src.flowinone.catalog.web_metrics import bind_origin
from src.flowinone.resource_library.database import get_resource_database
from test_quick_explore import album_detail_library, album_website_library, albums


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
            cover = page.locator(f'#item-{book} .gallery-card-media')
            expect(cover.locator('.gallery-type-badge')).to_have_text('100 張')
            explore = page.get_by_role('navigation', name='快速探索')
            expect(explore.get_by_role('heading', name='快速探索')).to_be_visible()
            expect(explore.locator('[data-explore-choice="outdoors"]')).to_be_visible()
            bounds = explore.bounding_box()
            assert 0 <= bounds['x'] and bounds['x'] + bounds['width'] <= width
            assert bounds['y'] + bounds['height'] <= page.locator('.gallery-card-media').first.bounding_box()['y'] < 900

            sort = page.get_by_role('combobox', name='結果排序', exact=True)
            expect(sort).to_have_value('recently_added')
            if review := os.environ.get('FLOWINONE_REVIEW_DIR'):
                page.screenshot(path=str(Path(review) / f'album-index-{width}.png'))
            with page.expect_navigation():
                sort.select_option('website_views')
            expect(sort).to_have_value('website_views')
            expect(page.locator('[data-navigator-item]').first).to_have_attribute('data-navigator-item', related[1])
            values = parse_qs(urlsplit(page.url).query)
            assert values['source'] == ['eagle', 'bookmarks'] and values['tags'] == ['outdoors']
            assert values['sort'] == ['website_views']
            with page.expect_navigation():
                sort.select_option('recently_added')
            expect(sort).to_have_value('recently_added')
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')

            cover.press('Enter')
            page.get_by_role('link', name='接著看 ↓').click()
            people = page.locator('[data-related-section="people"]')
            publisher = page.locator('[data-related-section="publisher"]')
            expect(people.locator('[data-related-album]')).to_have_count(2)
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
                assert params['channel'] == ['album'] and params['mode'] == ['non-h']
                assert params['source'] == ['eagle', 'bookmarks'] and params['ui'] == [ui]
                assert params['attribute'] == [condition]
                expect(page.locator('[data-navigator-item]')).to_have_count(2)
                expect(page.locator(f'#item-{match}')).to_have_count(1)
                page.goto(detail_url)
            browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=3)
