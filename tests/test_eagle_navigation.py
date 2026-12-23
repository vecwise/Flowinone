"""Follow generated source and Catalog links against the same synthetic Eagle library."""
import subprocess
from threading import Thread
from urllib.parse import parse_qs, urlsplit

import pytest
from bs4 import BeautifulSoup
from PIL import Image
from playwright.sync_api import expect, sync_playwright
from werkzeug.serving import make_server

from src.file_handler import eagle_integration as integration
from src.flowinone.catalog import eagle_sync
from src.flowinone.catalog.reading import ReadingService
from test_eagle_albums import albums

TAG = '海岸/日落 #1 + 50%'


@pytest.fixture
def media_links(albums, monkeypatch, tmp_path):
    app, client, db, sync, *_ = albums
    rows = [
        dict(id='photo', name='Coast photo', ext='JPG', fileName='日落 #1 + 50%.JPG'),
        dict(id='clip', name='Coast clip', fileName='海岸 #2 + 50%.MP4'),
        dict(id='movie', name='Coast movie', ext='.MP4', fileName='Movie.mp4'),
    ]
    for row in rows:
        row['tags'] = [TAG, 'Coast']
        path = tmp_path / 'images' / (row['id'] + '.info') / row['fileName']
        path.parent.mkdir(parents=True)
        if row['id'] == 'photo':
            Image.new('RGB', (80, 60), 'teal').save(path)
        else:
            subprocess.run(['ffmpeg', '-loglevel', 'error', '-f', 'lavfi', '-i', 'color=s=160x90:r=10',
                            '-t', '1', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', str(path)], check=True)

    def listing(*args, offset=0, limit=120, tags=None, **kwargs):
        if tags:
            assert tags in ([TAG], ['Coast'], ['design'])
        return dict(status='success', data=rows[offset:offset + limit],
                    pagination=dict(total=len(rows), offset=offset, limit=limit))

    monkeypatch.setattr(integration, '_get_eagle_library_path', lambda: str(tmp_path))
    monkeypatch.setattr(integration.EG, 'EAGLE_list_items', listing)
    monkeypatch.setattr(integration.EG, 'EAGLE_query_items', listing)
    monkeypatch.setattr(integration.EG, 'EAGLE_get_tags', lambda: dict(status='success', data=[TAG]))
    monkeypatch.setattr(integration.EG, 'EAGLE_get_item_info', lambda key: dict(
        status='success', data=next(row for row in rows if row['id'] == key)))
    monkeypatch.setattr(eagle_sync, 'get_eagle_catalog_page', integration.get_eagle_catalog_page)
    result = sync.sync(['eagle'])['eagle']
    assert result['status'] == 'complete', result
    ids = {row['id']: ReadingService(db).for_origin('eagle', row['id']) for row in rows}
    return app, client, ids


@pytest.mark.parametrize('entry', ['/search?query=Coast', '/EAGLE_stream/', '/navigator/?q=Coast&source=eagle',
                                   '/navigator/?tags=Coast&source=eagle', '/navigator/?channel=video&source=eagle'])
def test_eagle_search_destinations(media_links, entry):
    _, client, ids = media_links
    catalog = entry.startswith('/navigator/')
    page = BeautifulSoup(client.get(entry, follow_redirects=True).data, 'html.parser')
    for key, item_id in ids.items():
        video = key != 'photo'
        if not video and 'channel=video' in entry:
            continue
        card = page.select_one('#item-' + (item_id if catalog else key))
        assert card, (entry, key)
        link = card.select_one('h3 a')['href']
        response = client.get(link, follow_redirects=True)
        assert response.status_code == 200, (entry, link)
        reader = BeautifulSoup(response.data, 'html.parser')
        media = reader.select_one('.video-watch-stage video' if video else '[data-viewer-image]')
        assert media, (entry, link)
        content = client.get(media['src'], follow_redirects=True)
        assert content.status_code == 200 and content.mimetype.startswith('video/' if video else 'image/')
        content.close()


@pytest.mark.parametrize('width', [1280, 1440])
@pytest.mark.parametrize('catalog', [False, True], ids=['tag', 'search'])
def test_eagle_navigation_desktop(media_links, width, catalog):
    app, _, ids = media_links
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f'http://127.0.0.1:{server.server_port}'
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel='chrome')
            page = browser.new_page(viewport={'width': width, 'height': 900})
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.on('response', lambda r: errors.append((r.status, r.url)) if r.status >= 400 else None)
            if catalog:
                # A keyboard user can focus the next result before the gallery finishes restoring layout.
                page.add_init_script('''window.addEventListener('load', () => {
                    if (location.pathname === '/navigator/' && location.hash) {
                        document.querySelector('[data-card-type="image"] .gallery-card-media')?.focus();
                    }
                });''')
                assert page.goto(base + '/navigator/?q=Coast&source=eagle').ok
            else:
                assert page.goto(base + '/EAGLE_tags/').ok
                with page.expect_response(lambda r: r.request.resource_type == 'document'
                                          and urlsplit(r.url).path.startswith('/EAGLE_tag/')) as navigation:
                    page.locator('.gallery-card-media').first.click()
                assert navigation.value.ok
                expect(page.locator('.eagle-title h1')).to_contain_text(TAG)
            listing = urlsplit(page.url)
            for key in ('clip', 'photo'):
                video = key == 'clip'
                card = page.locator('#item-' + (ids[key] if catalog else key))
                reader = ('watch' if video else 'view') if catalog else ('EAGLE_video' if video else 'EAGLE_image')
                target = f'/{reader}/{ids[key] if catalog else key}/'
                link = card.locator('.gallery-card-media' if catalog else 'h3 a')
                expect(link).to_be_visible()
                if catalog and not video:
                    page.evaluate('() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))')
                    expect(link).to_be_focused()
                with page.expect_response(lambda r: r.request.resource_type == 'document'
                                          and urlsplit(r.url).path == target) as navigation:
                    link.press('Enter')
                assert navigation.value.ok, page.url
                if video:
                    expect(page.locator('.video-watch-stage video')).to_have_js_property('duration', 1)
                    page.locator('.video-watch-back').click()
                else:
                    expect(page.locator('[data-viewer-image]')).to_have_js_property('naturalWidth', 80)
                    page.locator('.detail-reading-nav a').first.click()
                expect(card).to_be_visible()
                assert urlsplit(page.url).path == listing.path
                for field, values in parse_qs(listing.query).items():
                    assert parse_qs(urlsplit(page.url).query)[field] == values
            assert not errors
            browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


def test_follow_internal_links(media_links, monkeypatch):
    from src.flowinone.web import route_guide

    _, client, ids = media_links
    monkeypatch.setattr(route_guide.eagle_client, 'library_info', lambda: {'status': 'success', 'data': {}})
    monkeypatch.setattr(route_guide.eagle_client, 'get_smart_folders', lambda **kw: {'status': 'success', 'data': []})
    monkeypatch.setattr('src.flowinone.web.eagle.get_eagle_folders', lambda: ({'name': 'Folders'}, []))
    monkeypatch.setattr('src.flowinone.web.eagle.get_eagle_smart_folders', lambda: ({'name': 'Smart'}, []))
    pages = ['/home/general/', '/home/nsfw/', '/home/music/', '/directory/people/', '/navigator/?q=Coast',
             '/navigator/?channel=video', '/navigator/?channel=album', '/navigator/?tags=Coast',
             '/search?query=Coast', '/EAGLE_tags/', '/EAGLE_stream/', '/EAGLE_image/photo/', '/EAGLE_video/clip/',
             f"/view/{ids['photo']}/?source=eagle", f"/watch/{ids['clip']}/?source=eagle"]
    # The guide also contains deliberately disabled tests (e.g. /debug/) and POST tools.
    guide = BeautifulSoup(client.get('/route-guide/').data, 'html.parser')
    urls = {link['href']: '/route-guide/' for link in guide.select('.is-ready + .action-row a[href^="/"]')}
    assert '/faces/' in urls
    for entry in pages:
        response = client.get(entry, follow_redirects=True)
        assert response.status_code == 200, entry
        page = BeautifulSoup(response.data, 'html.parser')
        if entry.startswith('/watch/'):
            assert page.select_one('#related [data-related-item]')
        for link in page.select('a[href^="/"]'):
            urls.setdefault(link['href'].split('#')[0], entry)
    print('Auditing', len(urls), 'destinations')
    failures = []
    for url, entry in urls.items():
        assert url.startswith('/') and not url.startswith('//')
        with client.get(url, follow_redirects=True) as response:
            if response.status_code != 200:
                failures.append((entry, url, response.status_code))
    assert not failures
