"""Bookmarks open matching Catalog downloads from Info and quick preview."""

import json
from contextlib import closing
from threading import Thread
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
from bs4 import BeautifulSoup
from sqlalchemy import text
from werkzeug.serving import make_server
from card_menu_checks import check_outside_clicks

from run import create_app
from src.file_handler import item_db
from src.flowinone.catalog.albums import album_source_key, sync_albums
from src.flowinone.catalog.bookmark_archive import BookmarkArchiveService
from src.flowinone.catalog.browse import CatalogService
from src.flowinone.catalog.query import CatalogQuery
from src.flowinone.catalog.classification import ClassificationService
from src.flowinone.catalog.sync import CatalogSyncService
from src.flowinone.resource_library.database import get_resource_database
from src.flowinone.resource_library.importers import BookmarkRecord
from src.flowinone.resource_library.service import ResourceService


VIDEO_URL = 'https://www.youtube.com/watch?v=abcdefghijk'
ALBUM_URL = 'https://example.com/gallery/one?id=10'
UNMATCHED_URL = 'https://example.com/gallery/one?id=11'


@pytest.fixture
def downloads(tmp_path, monkeypatch, automatic_eagle, automatic_local):
    monkeypatch.setattr('src.flowinone.web.common.compute_feature_flags', lambda: {
        'eagle': True, 'chrome': True, 'youtube': True, 'db': True,
    })
    monkeypatch.setattr('src.flowinone.catalog.blueprint.is_eagle_available', lambda: True)
    monkeypatch.setattr('src.flowinone.catalog.presentation.resolve_bookmark_ids', lambda *args: [])
    monkeypatch.setattr('src.flowinone.catalog.media.local_media_url_rules',
                        lambda: {'album': (('example.com', '/gallery/%'),)})
    folders = {'work': {'name': 'Downloaded album'}, 'mixed': {'name': 'Mixed folder'}}
    for module in ('targets', 'folders'):
        monkeypatch.setattr(f'src.flowinone.catalog.{module}.get_eagle_catalog_folders',
                            lambda **kwargs: ('legacy', folders))
    monkeypatch.setattr(item_db, 'ITEM_DB_PATH', str(tmp_path / 'items.db'))
    app = create_app({'TESTING': True, 'FLOWINONE_CATALOG_SYNC_INLINE': False,
                      'FLOWINONE_RESOURCE_DB_PATH': str(tmp_path / 'resources.db'),
                      'FLOWINONE_RESOURCE_LINK_THUMBNAILS': False})
    db = get_resource_database(tmp_path / 'resources.db')
    sync = CatalogSyncService(db)
    bookmarks = {
        'video': BookmarkRecord('https://youtu.be/abcdefghijk?si=tracking', 'Bookmarked video'),
        'album': BookmarkRecord(ALBUM_URL + '&utm_source=bookmark', 'Bookmarked album'),
        'missing': BookmarkRecord(UNMATCHED_URL, 'Bookmarked album without a copy'),
    }
    ResourceService(db, link_thumbnail_cache=False).import_records(bookmarks.values(), enqueue=False)
    ids = {}
    with db.write_transaction() as conn:
        sync._sync_resources(conn)
        for name, bookmark in bookmarks.items():
            identity, url = sync._url_identity(bookmark.url)
            ids[name] = sync._upsert(conn, identity_key=identity, source_kind='bookmarks', source_key=name,
                                    item_type='bookmark', title=bookmark.title, original_url=url, detail_uri=url)

        sync._sync_local_rows(conn, [{'item_id': 'clip', 'item_type': 'video', 'name': 'Downloaded video',
                                     'relative_path': 'clip.mp4', 'source_url': VIDEO_URL}])
        ids['download'] = conn.execute(text("SELECT catalog_item_id FROM catalog_origins "
                                            "WHERE source_kind='local' AND source_key='clip'")).scalar_one()
        for key, url, memberships in (
            ('page1', ALBUM_URL, ['work', 'mixed']),
            ('page2', ALBUM_URL, ['work']),
            ('foreign-page', 'https://example.com/different-work', ['mixed']),
        ):
            sync._upsert(conn, identity_key=key, source_kind='eagle', source_key=key, item_type='image',
                         title=key, original_url=url, detail_uri=f'/EAGLE_image/{key}/',
                         metadata={'folders': memberships}, seen_at='scan')
        sync_albums(sync, conn, folders=folders, library='legacy', library_path=None, scan_id='scan')
        ids['book'] = conn.execute(text('SELECT catalog_item_id FROM catalog_origins WHERE source_key=:key'),
                                   {'key': album_source_key('legacy', 'work')}).scalar_one()
        info = dict(conn.execute(text("SELECT catalog_item_id,source_key FROM catalog_origins "
                                      "WHERE source_kind='resources'")).tuples().all())
    return app, db, ids, info


def test_links_use_only_available_matching_media_and_support_old_local_metadata(downloads):
    app, db, ids, info = downloads
    client = app.test_client()
    back = '/navigator/?source=bookmarks&archive=archived&q=Bookmarked'

    def links(name, qs='source=bookmarks'):
        response = client.get(f'/api/catalog/items/{ids[name]}?{qs}')
        assert response.status_code == 200
        return response.json.get('bookmark_media_links', [])

    assert [urlsplit(link['url']).path for link in links('video')] == [f"/watch/{ids['download']}/"]
    assert [urlsplit(link['url']).path for link in links('album')] == [f"/albums/{ids['book']}/"]
    assert links('missing') == []
    info_page = client.get(f"/library/items/{ids['album']}/")
    assert info_page.status_code == 200
    album_link = BeautifulSoup(info_page.data, 'html.parser').select_one('[data-bookmark-media-link]')
    assert urlsplit(album_link['href']).path == f"/albums/{ids['book']}/"
    no_match = client.get(f"/resources/{info[ids['missing']]}/")
    assert no_match.status_code == 200
    assert not BeautifulSoup(no_match.data, 'html.parser').select('[data-bookmark-media-link]')

    # Simulate an indexed local video from before the Catalog copied its URL.
    with closing(item_db._get_db_connection()) as conn, conn:
        conn.execute('''INSERT INTO items (item_id,name,data_source,item_type,tags,relative_path,
            absolute_path,library_root,source_url) VALUES ('clip','Video','local','video','[]','clip.mp4',
            '/fixture/clip.mp4','/fixture',?)''', (VIDEO_URL,))
    with db.write_transaction() as conn:
        conn.execute(text("UPDATE catalog_origins SET original_url=NULL WHERE source_kind='local'"))
        conn.execute(text("DELETE FROM catalog_metric_links WHERE origin_id IN "
                          "(SELECT id FROM catalog_origins WHERE source_kind='local')"))
        duplicate = CatalogSyncService(db)._upsert(conn, identity_key='copy', source_kind='eagle', source_key='copy',
            item_type='video', title='Eagle copy', original_url=VIDEO_URL, detail_uri='/EAGLE_video/copy/')
    copies = links('video')
    assert [link['label'] for link in copies] == [
        '觀看已下載影片 · Downloaded video（本機）', '觀看已下載影片 · Eagle copy（EAGLE）',
    ]
    ClassificationService(db).update(duplicate, {'browse_mode': ['NSFW']})
    assert [link['label'] for link in links('video')] == ['觀看已下載影片']
    # Another mode's copy still counts for duplicate prevention, even without a visible badge.
    pending = client.get('/api/catalog/items?mode=general&source=bookmarks&copy_status=missing_eagle')
    assert pending.status_code == 200
    assert [item['id'] for item in pending.json['items']] == [ids['missing']]

    BookmarkArchiveService(db).set_archived(ids['video'], True)
    archived = links('video', 'source=bookmarks&archive=archived')
    assert len(archived) == 1
    response = client.get(archived[0]['url'] + '&' + urlencode({'return_to': back}))
    assert response.status_code == 200
    video = BeautifulSoup(response.data, 'html.parser')
    assert video.select_one('video')['src'].startswith(f"/catalog/items/{ids['download']}/video?source=local")
    assert video.select_one('.video-watch-back')['href'] == back

    with db.write_transaction() as conn:
        conn.execute(text("UPDATE catalog_origins SET stale=1 WHERE source_kind='local'"))
    assert links('video', 'source=bookmarks&archive=archived') == []


@pytest.mark.parametrize('bookmark_path,eagle_path,annotation_path,linked', [
    ('/video/31321/%E5%8E%9F%E9%A1%8C', '/video/31321/%E5%8E%9F%E9%A1%8C', '/video/31321/原題', True),
    ('/video/31321/%e5%8e%9f%e9%a1%8c', '/video/31321/%E5%8E%9F%E9%A1%8C', None, True),
    ('/video/31321/原%E9%A1%8C', '/video/31321/%E5%8E%9F題', None, True),
    ('/video/31321/slug', '/video/31321/slug', '/video/31321/new-slug', True),
    ('/video/a%2Fb', '/video/a/b', None, False),
    ('/video/watch?id=2', '/video/watch?id=3', None, False),
])
def test_links_compare_original_media_urls_and_preserve_url_boundaries(
        downloads, bookmark_path, eagle_path, annotation_path, linked):
    app, db, _, _ = downloads
    sync = CatalogSyncService(db)
    site = 'https://example.test'
    url = site + bookmark_path
    with db.write_transaction() as conn:
        bookmark_id = sync._upsert(conn, identity_key='browser-copy', source_kind='bookmarks',
            source_key='browser-copy', item_type='bookmark', title='Saved clip', original_url=url, detail_uri=url)
        eagle_id = sync._upsert(conn, identity_key='eagle-copy', source_kind='eagle',
            source_key='eagle-copy', item_type='video', title='Indexed clip', original_url=site + eagle_path,
            detail_uri='/EAGLE_video/eagle-copy/',
            description=json.dumps({'url': site + annotation_path}) if annotation_path else '')

    response = app.test_client().get(f'/api/catalog/items/{bookmark_id}?source=bookmarks')
    assert response.status_code == 200
    destinations = [urlsplit(link['url']).path for link in response.json['bookmark_media_links']]
    assert destinations == ([f'/watch/{eagle_id}/'] if linked else [])


@pytest.mark.parametrize('bookmark,source,refresh,linked', [
    ('https://stream-alt.test/videos/221/old', 'https://www.stream.test/videos/221/new', None, True),
    ('https://www.watch-alt.test/embed/ab123', 'https://www.watch.test/view_video.php?viewkey=ab123', None, True),
    ('https://www.watch-alt.test/embed/ab123', 'https://www.watch.test/view_video.php?viewkey=cd123', None, False),
    ('https://jp.clips.test/a12bc/video/old', 'https://clips-alt.test/a12bc/video/new', None, True),
    ('https://www.members.test/v/345.html', 'https://www.members.test/videos/345/another-title', None, True),
    ('https://www.films.test/video.ab12/old-title', 'https://www.films.test/video.ab12/new-title', None, True),
    ('https://clips.test/a12bc/video/old', 'https://clips.test/zzz01/playlist/set',
     {'url': 'https://clips.test/a12bc/video/renamed'}, True),
    ('https://www.members.test/v/345.html', 'https://player.example.test/watch/abc123',
     {'url': 'https://www.members.test/v/345.html'}, True),
    ('https://clips.test/a12bc/video/old', 'https://clips.test/zzz01/playlist/set',
     {'nextVideo': {'url': 'https://clips.test/a12bc/video/old'}}, False),
    ('https://clips.test/a12bc/video/old', 'https://clips.test/zzz01/playlist/set',
     {'url': 'https://clips.test/a12bc/video/old', 'sourceStatus': 'http_404'}, False),
    ('https://clips.test/a12bc/video/old', 'https://clips.test/other/video/a-different-video',
     {'url': 'https://clips.test/a12bc/video/old'}, False),
    ('https://clips.test/a12bc/video/old', 'https://clips.test.example.test/a12bc/video/old', None, False),
])
def test_eagle_download_matches_video_ids_and_own_refresh_urls(downloads, bookmark, source, refresh, linked):
    app, db, _, _ = downloads
    sync = CatalogSyncService(db)
    if refresh is not None:
        refresh = {**refresh, 'fieldCoverage': {'version': 1, 'statuses': {}, 'values': {}}}
    with db.write_transaction() as conn:
        bookmark_id = sync._upsert(conn, identity_key='video-bookmark', source_kind='bookmarks',
            source_key='video-bookmark', item_type='video', title='Saved clip',
            original_url=bookmark, detail_uri=bookmark)
        eagle_id = sync._upsert(conn, identity_key='downloaded-clip', source_kind='eagle',
            source_key='downloaded-clip', item_type='video', title='Indexed clip',
            original_url=source, detail_uri='/EAGLE_video/downloaded-clip/', eagle_refresh=refresh,
            description=json.dumps({'metadata': refresh}) if refresh else '')

    response = app.test_client().get(f'/api/catalog/items/{bookmark_id}?source=bookmarks&channel=video')
    assert response.status_code == 200
    destinations = [urlsplit(link['url']).path for link in response.json['bookmark_media_links']]
    assert destinations == ([f'/watch/{eagle_id}/'] if linked else [])


@pytest.mark.parametrize('platform', ['photo', 'comic'])
def test_album_links_use_a_shared_gallery_id_from_available_image_sources(downloads, platform):
    app, db, _, _ = downloads
    sync = CatalogSyncService(db)
    if platform == 'photo':
        bookmark_url = 'https://photo-alt.test/photo/id-ab01234567890.html'
        same_gallery = (
            ('https://img.photo.test/photos2/ab01234567890/001.jpg', ''),
            ('https://tw.photo.test/photoShow.php?server=1&id=ab01234567890&index=2', ''),
        )
        other_gallery = ('https://img.photo.test/photos/ab11111111111/999.jpg', '')
    else:
        bookmark_url = 'https://www.comic.test/photos-slide-aid-123456.html'
        annotation = json.dumps({'source': 'https://www.comic.test/photos-index-aid-123456.html'})
        same_gallery = (('https://images.example.test/001.jpg', annotation),
                        ('https://images.example.test/002.jpg', annotation))
        other_gallery = ('https://images.example.test/999.jpg',
                         json.dumps({'source': 'https://www.comic.test/photos-index-aid-123457.html'}))
    folders = {key: {'name': key} for key in ('whole', 'mixed', 'unknown')}
    with db.write_transaction() as conn:
        bookmark_id = sync._upsert(conn, identity_key='gallery-bookmark', source_kind='bookmarks',
            source_key='gallery-bookmark', item_type='album', title='Gallery bookmark',
            original_url=bookmark_url, detail_uri=bookmark_url)
        for key, ((url, annotation), memberships) in enumerate((
            (same_gallery[0], ['whole', 'mixed', 'unknown']),
            (same_gallery[1], ['whole']),
            (other_gallery, ['mixed']),
            (('', ''), ['unknown']),
        )):
            source_key = f'gallery-page-{key}'
            sync._upsert(conn, identity_key=source_key, source_kind='eagle', source_key=source_key,
                item_type='image', title=source_key, original_url=url, detail_uri=f'/EAGLE_image/{source_key}/',
                description=annotation, metadata={'folders': memberships}, seen_at='gallery-scan')
        sync_albums(sync, conn, folders=folders, library='legacy', library_path=None, scan_id='gallery-scan')
        album_id = conn.execute(text('SELECT catalog_item_id FROM catalog_origins WHERE source_key=:key'),
                                {'key': album_source_key('legacy', 'whole')}).scalar_one()

    response = app.test_client().get(f'/api/catalog/items/{bookmark_id}?source=bookmarks&channel=album')
    assert response.status_code == 200
    links = response.json['bookmark_media_links']
    assert [(link['label'], urlsplit(link['url']).path) for link in links] == [
        ('瀏覽已下載相簿', f'/albums/{album_id}/'),
    ]


@pytest.mark.parametrize('width,ui', [(1280, 'workbench'), (1440, 'baseline')])
def test_desktop_opens_video_and_album_from_both_bookmark_surfaces(downloads, width, ui):
    playwright = pytest.importorskip('playwright.sync_api')
    app, db, ids, info = downloads
    with db.write_transaction() as conn:
        eagle_copy = CatalogSyncService(db)._upsert(conn, identity_key='long-eagle-copy', source_kind='eagle',
            source_key='long-eagle-copy', item_type='video', title='UnbrokenVideoTitle' * 20,
            original_url=VIDEO_URL, detail_uri='/EAGLE_video/long-eagle-copy/')
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f'http://127.0.0.1:{server.server_port}'
    try:
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(channel='chrome', headless=True)
            page = browser.new_page(viewport={'width': width, 'height': 900})
            page.set_default_timeout(8000)
            for name, destination, reader, back_selector in (
                ('video', f"/watch/{ids['download']}/", '[data-video-watch] video', '.video-watch-back'),
                ('album', f"/albums/{ids['book']}/", '[data-album-reader]', '[data-album-return]'),
            ):
                back = f'/navigator/?source=bookmarks&channel={name}&q=Bookmarked&ui={ui}'
                assert page.goto(base + back).ok
                card = page.locator(f"#item-{ids[name]}")
                badge = card.locator('[data-bookmark-copy]')
                playwright.expect(badge).to_be_visible()
                playwright.expect(badge).to_have_text('✓ Eagle')
                playwright.expect(card.locator('[data-quick-eagle]')).to_be_disabled()
                expected_copy = f'/watch/{eagle_copy}/' if name == 'video' else destination
                assert urlsplit(badge.get_attribute('href')).path == expected_copy
                assert parse_qs(urlsplit(badge.get_attribute('href')).query)['return_to'] == [back]
                card.hover()
                assert badge.evaluate('''badge => {
                    const b = badge.getBoundingClientRect();
                    const controls = badge.closest('.gallery-card').querySelectorAll('.gallery-card-actions > button, .gallery-card-more > summary');
                    return Array.from(controls).every(el => {
                        const c = el.getBoundingClientRect();
                        return !c.width || b.right <= c.left || b.left >= c.right || b.top >= c.bottom || b.bottom <= c.top;
                    });
                }''')
                card.get_by_role('button', name=f'快速預覽：Bookmarked {name}').click()
                preview = page.locator('[data-gallery-detail]')
                link_selector = f'[data-bookmark-media-link][href^="{destination}"]'
                action = preview.locator(link_selector)
                action.press('Enter')
                assert urlsplit(page.url).path == destination
                playwright.expect(page.locator(reader).first).to_be_visible()
                page.locator(back_selector).click()
                assert page.url == base + back

                page.locator(f"#item-{ids[name]} .gallery-card-media").click()
                surface = 'watch' if name == 'video' else 'albums'
                assert urlsplit(page.url).path == f'/{surface}/{ids[name]}/'
                if name == 'video':
                    assert page.locator('.video-reading-header').evaluate('''header => {
                        const area = header.closest('.media-reading-content').getBoundingClientRect();
                        return Array.from(header.querySelectorAll('[data-bookmark-media-link]'))
                            .every(link => link.getBoundingClientRect().right <= area.right + 1);
                    }''')
                page.locator(link_selector).click()
                assert urlsplit(page.url).path == destination
                playwright.expect(page.locator(reader).first).to_be_visible()
                playwright.expect(page.locator('[data-bookmark-media-link]')).to_have_count(0)

                info_url = f"/resources/{info[ids[name]]}/?" + urlencode({'return_to': back, 'ui': ui})
                assert page.goto(base + info_url).ok
                playwright.expect(page.get_by_role('link', name='開啟原文', exact=True)).to_be_visible()
                page.locator(link_selector).click()
                assert urlsplit(page.url).path == destination
                assert parse_qs(urlsplit(page.url).query)['return_to'] == [back]
                playwright.expect(page.locator(reader).first).to_be_visible()

            assert page.goto(base + back).ok
            page.locator(f"#item-{ids['missing']}").get_by_role('button', name='快速預覽：Bookmarked album without a copy').press('Enter')
            playwright.expect(page.locator('[data-gallery-detail-launch]')).to_be_visible()
            playwright.expect(page.locator('[data-gallery-detail-bookmark-media]')).to_be_hidden()
            browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=3)


@pytest.fixture
def downloader(monkeypatch):
    """Exercise the actual Flask adapter without touching a live downloader."""
    import requests
    from types import SimpleNamespace

    state = SimpleNamespace(library='/test/demo.library', jobs={}, offline=False, requests=[], preview={})

    def send(session, method, url, *, headers, json, timeout, allow_redirects):
        assert not session.trust_env and not allow_redirects
        assert url.startswith('http://127.0.0.1:8765/api/')
        if state.offline:
            raise requests.ConnectionError
        path = url.split('/api/')[1]
        state.requests.append(path)
        if method == 'POST' and path != 'preview':
            assert headers == {'X-Downloader-Token': 'private-test-token'}
        if path == 'config':
            result = {'token': 'private-test-token'}
        elif path == 'system':
            result = dict(eagle_connected=True, eagle_library=state.library, worker_running=True,
                          local_root='/test/local')
        elif path == 'preview':
            item = dict(supported='id=11' not in json['text'], site='Test site', url=json['text'],
                        kind='images' if '/gallery/' in json['text'] else 'video',
                        destination=json['destination'], source_key=json['text'])
            result = {'items': [{**item, **state.preview}]}
        elif path.startswith('jobs?'):
            assert method == 'GET'
            result = {'jobs': list(state.jobs.values())}
        elif path == 'jobs':
            assert json['origin'] in {'flowinone', 'flowinone-batch'}
            dest = json['destination']
            target = state.library if dest == 'eagle' else '/test/local'
            assert json.get('expected_eagle_library' if dest == 'eagle' else 'local_root') == target
            job_id = f'{len(state.jobs) + 1:032x}'
            state.jobs[job_id] = dict(id=job_id, origin=json['origin'], status='queued', destination=dest,
                                      destination_path=target, url=json['text'], source_key=json['text'])
            result = {'jobs': [state.jobs[job_id]]}
        else:
            job = state.jobs[path.split('/')[1]]
            if path.endswith('/cancel'):
                job['status'] = 'cancelled'
            if path.endswith('/retry'):
                job['status'] = 'queued'
            result = job
        return SimpleNamespace(status_code=200, json=lambda: result)

    monkeypatch.setattr(requests.Session, 'request', send)
    return state


def test_bookmark_download_checks_origin_and_confirmation(downloads, downloader):
    app, db, ids, info = downloads
    client = app.test_client()

    def call(action, name='video', **data):
        return client.post(f"/api/catalog/items/{ids[name]}/download",
                           json=dict(action=action, destination='eagle', **data))

    assert call('preview', 'download').status_code == 404
    assert call('preview', url=VIDEO_URL).status_code == 400
    assert call('preview', 'missing').status_code == 409
    preview = call('preview').json
    assert preview['target'] == downloader.library and not downloader.jobs
    downloader.library = '/test/switched.library'
    assert call('enqueue', proof=preview['proof']).status_code == 409
    assert not downloader.jobs
    queued = call('enqueue', proof=call('preview').json['proof'])
    assert queued.json['status'] == 'queued' and b'private-test-token' not in queued.data
    ticket = {key: queued.json[key] for key in ('job_id', 'proof')}
    assert call('cancel', 'album', **ticket).status_code == 409
    assert call('status', **ticket).json['status'] == 'queued'
    assert call('cancel', **ticket).json['status'] == 'cancelled'
    downloader.library = '/test/another.library'
    assert call('retry', **ticket).status_code == 409
    downloader.offline = True
    assert '啟動下載器' in call('preview').json['error']


@pytest.mark.parametrize('width,ui', [(1280, 'workbench'), (1440, 'baseline')])
def test_desktop_bookmark_download_queue(downloads, downloader, width, ui):
    playwright = pytest.importorskip('playwright.sync_api')
    app, db, ids, info = downloads
    alias = 'https://music.youtube.com/watch?v=abcdefghijk'
    with db.write_transaction() as conn:
        ids['alias'] = CatalogSyncService(db)._upsert(conn, identity_key='alias', source_kind='bookmarks',
            source_key='alias', item_type='bookmark', title='Bookmarked alternate link',
            original_url=alias, detail_uri=alias)
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(channel='chrome', headless=True)
            page = browser.new_page(viewport={'width': width, 'height': 900})
            page.set_default_timeout(6000)
            base = f'http://127.0.0.1:{server.server_port}/navigator/?source=bookmarks&q=Bookmarked&ui={ui}'
            assert page.goto(base).ok
            card = page.locator(f"#item-{ids['video']}")
            check_outside_clicks(page, card)
            card.hover()
            card.locator('[data-gallery-detail-open]').first.press('Enter')
            page.locator('[data-preview-download]').click()
            panel = page.locator('[data-download-dialog]')
            playwright.expect(panel).to_contain_text('/test/demo.library')
            assert not downloader.jobs
            panel.locator('[data-download-submit]').click()
            playwright.expect(panel).to_contain_text('等待下載')
            panel.get_by_text('取消下載', exact=True).click()
            playwright.expect(panel).to_contain_text('已取消')
            panel.get_by_text('重試', exact=True).click()
            playwright.expect(panel).to_contain_text('等待下載')
            panel.get_by_text('關閉', exact=True).click()
            page.keyboard.press('Escape')
            job = next(iter(downloader.jobs.values()))
            job.update(status='running', completed=1, total=3)
            card.hover()
            card.locator('.gallery-card-more summary').click()
            card.locator('[data-download-bookmark]').click()
            playwright.expect(panel).to_contain_text('下載中 1/3')
            job.update(status='succeeded', completed=3)
            playwright.expect(panel).to_contain_text('下載完成 3/3')
            playwright.expect(panel.get_by_text('取消下載', exact=True)).to_be_hidden()
            panel.get_by_text('關閉', exact=True).click()
            for name in ['video', 'alias', 'album', 'missing']:
                card = page.locator(f"#item-{ids[name]}")
                card.hover()
                card.locator('.gallery-card-more summary').click()
                card.locator('[data-select-download]').click()
            assert page.goto(f'http://127.0.0.1:{server.server_port}/?mode=general&ui={ui}').ok
            page.get_by_role('button', name='下載管理', exact=True).click()
            center = page.locator('[data-download-center]')
            center.get_by_role('button', name='待送出').click()
            playwright.expect(center.locator('li')).to_have_count(4)
            center.locator('li').filter(has_text='alternate link').get_by_text('移除').click()
            playwright.expect(center.locator('li')).to_have_count(3)
            center.locator('[data-start]').click()
            playwright.expect(page.locator('[data-download-dialog] li')).to_have_count(3)
            page.keyboard.press('Escape')
            assert page.goto(base).ok
            playwright.expect(page.locator('[data-download-tray]')).to_contain_text('3')
            card = page.locator(f"#item-{ids['alias']}")
            card.hover()
            card.locator('.gallery-card-more summary').click()
            card.locator('[data-select-download]').click()
            page.locator('[data-download-tray]').click()
            panel.locator('select').select_option('local')
            playwright.expect(panel).to_contain_text('不支援此書籤')
            playwright.expect(panel).to_contain_text('同批重複作品，略過')
            playwright.expect(panel.locator('[data-download-submit]')).to_contain_text('（2）')
            panel.locator('[data-download-submit]').click()
            playwright.expect(panel.locator('li').filter(has_text='等待下載')).to_have_count(2)
            assert len(downloader.jobs) == 3
            assert [j['origin'] for j in downloader.jobs.values()] == ['flowinone', 'flowinone-batch', 'flowinone-batch']
            assert panel.evaluate('(el) => el.scrollWidth <= el.clientWidth')
            panel.get_by_text('關閉', exact=True).click()
            page.get_by_role('button', name='下載管理', exact=True).click()
            playwright.expect(center.locator('li')).to_have_count(2)
            center.locator('li').first.get_by_text('取消下載').click()
            playwright.expect(center.locator('li')).to_have_count(1)
            center.get_by_role('button', name='歷史').click()
            playwright.expect(center).to_contain_text('下載完成')
            center.get_by_text('重試').click()
            playwright.expect(center.get_by_text('重試')).to_have_count(0)
            page.mouse.click(50, 400)
            playwright.expect(center).to_be_hidden()
            card = page.locator(f"#item-{ids['missing']}")
            card.hover()
            card.locator('.gallery-card-more summary').click()
            card.locator('[data-download-bookmark]').click()
            playwright.expect(panel).to_contain_text('不支援此書籤')
            playwright.expect(panel.locator('[data-download-submit]')).to_be_disabled()
            downloader.offline = True
            panel.get_by_text('重新預覽').click()
            playwright.expect(panel).to_contain_text('啟動下載器')
            browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=3)


def test_batch_download_links_match_single_and_respect_visibility(downloads):
    app, db, ids, _ = downloads
    client = app.test_client()
    endpoint = '/api/catalog/bookmark-media'
    selection = [ids[name] for name in ('video', 'album', 'missing')]
    links = client.post(endpoint, json={'item_ids': selection, 'mode': 'general'}).json['links']
    assert set(links) == set(selection[:2])
    for item_id in selection[:2]:
        assert links[item_id] == client.get(
            f'/api/catalog/items/{item_id}?source=bookmarks').json['bookmark_media_links']
    assert client.post(endpoint, json={'item_ids': selection, 'mode': 'music'}).json['links'] == {}
    assert client.post(endpoint, json={'item_ids': selection * 34, 'mode': 'general'}).status_code == 400
    with db.write_transaction() as conn:
        conn.execute(text("UPDATE catalog_origins SET stale=1 WHERE source_kind='local'"))
    remaining = client.post(endpoint, json={'item_ids': selection, 'mode': 'general'}).json['links']
    assert set(remaining) == {ids['album']}


@pytest.fixture
def quick_library(downloads, downloader, monkeypatch):
    from src.flowinone.catalog import eagle_library

    app, db, ids, _ = downloads
    live = {'identity': 'test-quick', 'path': downloader.library}
    monkeypatch.setattr(eagle_library, 'get_eagle_catalog_source', lambda **kwargs: dict(live))
    eagle_library.EagleLibraryService(db).pin(live['identity'])
    return live


def test_quick_requires_pinned_library(downloads, downloader, monkeypatch):
    app, db, ids, _ = downloads
    monkeypatch.setattr('src.flowinone.catalog.eagle_library.get_eagle_catalog_source',
                        lambda **kw: {'identity': 'unconfirmed', 'path': downloader.library})
    response = app.test_client().post(f"/api/catalog/items/{ids['video']}/download",
        json={'action': 'quick', 'destination': 'eagle'})
    assert response.status_code == 409 and '主要庫' in response.json['error']
    assert not downloader.jobs


def test_quick_guards_and_reuse(downloads, downloader, quick_library):
    app, db, ids, _ = downloads
    client = app.test_client()

    def quick(name='video', dest='eagle'):
        return client.post(f"/api/catalog/items/{ids[name]}/download", json=dict(action='quick', destination=dest))

    with db.write_transaction() as conn:
        for name, url in [('reserved', 'https://www.comic.test/photos-index-aid-1.html'),
                          ('page', 'https://example.com/author')]:
            ids[name] = CatalogSyncService(db)._upsert(conn, identity_key=name, source_kind='bookmarks',
                source_key=name, item_type='bookmark', title=name, original_url=url, detail_uri=url)
    assert quick('page').status_code == quick(dest='local').status_code == 409
    assert quick('reserved').status_code == 409
    assert client.post(f"/api/catalog/items/{ids['reserved']}/download",
                       json=dict(action='preview', destination='eagle')).status_code == 409
    page = BeautifulSoup(client.get('/navigator/?source=bookmarks&mode=general').data, 'html.parser')
    reserved = page.select_one(f"#item-{ids['reserved']}")
    assert reserved and not reserved.select('[data-quick-eagle], [data-download-bookmark], [data-select-download]')
    assert not page.select_one(f"#item-{ids['page']} [data-quick-eagle]")
    assert quick('download').status_code == 404
    assert not downloader.requests
    assert quick('missing').status_code == 409
    assert '已收錄' in quick('album').json['error']
    quick_library['identity'] = 'different'
    assert quick().status_code == 409
    quick_library['identity'] = 'test-quick'
    downloader.library = '/test/switched.library'
    assert quick().status_code == 409
    downloader.library = quick_library['path']
    downloader.preview.update(kind='images')
    assert quick().status_code == 409
    downloader.preview.update(kind='video', route='manga:comic')
    assert quick().status_code == 409
    assert not downloader.jobs
    downloader.preview.clear()
    queued = quick().json
    job_id = queued['job_id']
    quick_library['identity'] = 'different'
    retry = client.post(f"/api/catalog/items/{ids['video']}/download", json=dict(
        action='retry', destination='eagle', job_id=job_id, proof=queued['proof']))
    assert retry.status_code == 409 and not any(path.endswith('/retry') for path in downloader.requests)
    quick_library['identity'] = 'test-quick'
    assert quick().json['job_id'] == job_id
    downloader.jobs[job_id]['status'] = 'succeeded'
    assert '完成紀錄' in quick().json['error']
    assert len(downloader.jobs) == 1
    downloader.preview.update(supported=True)
    assert quick('missing').json['status'] == 'queued'
    assert len(downloader.jobs) == 2


@pytest.mark.parametrize('width,ui', [(1280, 'workbench'), (1440, 'baseline')])
def test_desktop_quick_eagle_and_badge(downloads, downloader, quick_library, width, ui):
    from playwright.sync_api import expect, sync_playwright
    app, db, ids, _ = downloads
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel='chrome')
            page = browser.new_page(viewport={'width': width, 'height': 900})
            page.set_default_timeout(7500)
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.goto(f'http://127.0.0.1:{server.server_port}/navigator/?source=bookmarks&q=Bookmarked&ui={ui}')
            card = page.locator(f"#item-{ids['video']}")
            badge = card.locator('[data-bookmark-copy]')
            expect(badge).to_have_text('✓ 本機')
            card.hover()
            card.locator('details.gallery-card-more summary').click()
            card.get_by_role('button', name='下載至 Eagle').click()
            expect(page.locator('[data-download-dialog]')).to_be_hidden()
            expect(badge).to_contain_text('等待下載')
            expect(page.locator('.card-notice')).to_contain_text('Eagle')
            assert len(downloader.jobs) == 1
            job = next(iter(downloader.jobs.values()))
            job.update(status='running', completed=1, total=4)
            page.reload()
            expect(badge).to_contain_text('25%', timeout=7500)
            job.update(status='failed', error='test failure')
            expect(badge).to_contain_text('下載失敗')
            assert 'test failure' in badge.get_attribute('title')
            badge.press('Enter')
            dialog = page.locator('[data-download-dialog]')
            dialog.get_by_role('button', name='重試').click()
            expect(dialog).to_contain_text('等待下載')
            dialog.get_by_role('button', name='關閉').click()
            job.update(status='succeeded')
            expect(badge).to_contain_text('下載完成')
            with db.write_transaction() as conn:
                copy = CatalogSyncService(db)._upsert(conn, identity_key='synced', source_kind='eagle',
                    source_key='synced', item_type='video', title='Synced', original_url=VIDEO_URL,
                    detail_uri='/EAGLE_video/synced/')
            expect(badge).to_have_text('✓ Eagle', timeout=10000)
            assert urlsplit(badge.get_attribute('href')).path == f'/watch/{copy}/'
            # Exercise an album from the compact information list as well.
            downloader.preview.update(supported=True)
            page.goto(page.url + '&view=list')
            album = page.locator(f"#item-{ids['missing']}")
            album.hover()
            album.locator('.gallery-card-more summary').click()
            album.get_by_role('button', name='下載至 Eagle').click()
            status = album.locator('[data-bookmark-copy]')
            expect(status).to_contain_text('等待下載')
            assert len(downloader.jobs) == 2
            assert status.evaluate('''badge => {
                const rect = badge.getBoundingClientRect();
                const cover = badge.closest('.gallery-card').querySelector('.gallery-card-media').getBoundingClientRect();
                return rect.left >= cover.left && rect.right <= cover.right && rect.top >= cover.top && rect.bottom <= cover.bottom;
            }''')
            assert not errors
            browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=3)
        server.server_close()


def test_download_center_tracks_visible_receipts_once(downloads, downloader, quick_library, monkeypatch):
    app, db, ids, _ = downloads
    client = app.test_client()
    calls = []
    monkeypatch.setattr('src.flowinone.catalog.eagle_library.EagleLibraryService.queue_sync',
                        lambda self, **kw: calls.append(kw))
    receipt = client.post(f"/api/catalog/items/{ids['video']}/download",
                          json=dict(action='quick', destination='eagle')).json
    key = receipt['job_id']
    job = downloader.jobs[key]
    # A normalized URL must still resolve through the submitted bookmark.
    job.update(url='https://example.test/canonical', status='succeeded', total=1, completed=1)
    data = dict(view='watch', mode='music', job_ids=[key])
    assert client.post('/api/catalog/downloads', json=data).json['items'] == []
    assert not calls
    data.update(mode='general')
    for _ in range(2):
        item, = client.post('/api/catalog/downloads', json=data).json['items']
        assert item['proof'] == receipt['proof'] and item['status'] == 'succeeded'
        assert 'url' not in item and 'destination_path' not in item
    assert calls == [dict(after_write=True)]
    with db.write_transaction() as conn:
        conn.execute(text("UPDATE catalog_origins SET stale=1 WHERE source_kind='bookmarks'"))
    assert client.post('/api/catalog/downloads', json=data).json['items'] == []


def test_copy_status_before_pagination(downloads):
    app, db, ids, _ = downloads
    with app.test_request_context('/navigator/'):
        service = CatalogService(db)
        for status, names in [('missing_eagle', {'video', 'missing'}), ('eagle', {'album'}),
                              ('local_only', {'video'}), ('none', {'missing'}),
                              ('', {'video', 'album', 'missing'})]:
            query = CatalogQuery.create(copy_status=status, sources=['bookmarks'], limit=1, sort='title')
            found = []
            while True:
                page = service.list(query, include_facets=False)
                assert page['total_estimate'] == len(names)
                found.extend(item['id'] for item in page['items'])
                if not page['next_cursor']:
                    break
                query = CatalogQuery.create(**{**query.public_dict(), 'cursor': page['next_cursor']})
            assert sorted(found) == sorted(ids[name] for name in names)


def test_copy_status_saved_search_tracks_eagle_sync(downloads):
    app, db, ids, _ = downloads
    with app.test_request_context('/navigator/'):
        service = CatalogService(db)
        saved = service.save_search('待收錄', {'copy_status': 'missing_eagle'}, pinned=False)
        query = CatalogQuery.create(**saved['query'])
        assert query.copy_status == 'missing_eagle'
        assert {row['id'] for row in service.list(query)['items']} == {ids['video'], ids['missing']}
        with db.write_transaction() as conn:
            CatalogSyncService(db)._upsert(conn, identity_key='eagle-clip', source_kind='eagle',
                source_key='eagle-clip', item_type='video', title='Indexed clip',
                original_url=VIDEO_URL, detail_uri='/EAGLE_video/eagle-clip/')
            service.mark_browse_data_changed(db, connection=conn)
        assert [row['id'] for row in service.list(query)['items']] == [ids['missing']]


@pytest.mark.parametrize('width,ui', [(1280, 'workbench'), (1440, 'baseline')])
def test_desktop_copy_status(downloads, width, ui):
    from playwright.sync_api import expect, sync_playwright
    app, _, ids, _ = downloads
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel='chrome')
            page = browser.new_page(viewport={'width': width, 'height': 900})
            page.set_default_timeout(4000)
            page.goto(f'http://127.0.0.1:{server.server_port}/navigator/?source=bookmarks&ui={ui}')
            page.locator('.navigator-advanced > summary').click()
            panel = page.locator('.catalog-filter-panel')
            panel.evaluate('(node) => { window.originalFilterPanel = node; }')
            position = panel.bounding_box()
            # A failed request must leave both the existing cards and the menu intact.
            previous = page.locator('[data-navigator-item]').all_text_contents()
            page.route('**/navigator/?*', lambda route: route.fulfill(status=503), times=1)
            page.get_by_label('收錄狀態', exact=True).select_option('missing_eagle')
            retry = panel.get_by_role('button', name='重試', exact=True)
            expect(retry).to_be_visible()
            assert page.locator('[data-navigator-item]').all_text_contents() == previous
            with page.expect_response(lambda response: response.request.headers.get('x-flowinone-fragment') == 'catalog-filters') as update:
                retry.click()
            assert update.value.request.resource_type == 'fetch'
            assert '<html' not in update.value.text().lower()
            for status, names in [('missing_eagle', {'video', 'missing'}), ('eagle', {'album'}),
                                  ('', {'video', 'album', 'missing'})]:
                if status != 'missing_eagle':
                    page.get_by_label('收錄狀態', exact=True).select_option(status)
                page.wait_for_url(lambda url: parse_qs(urlsplit(url).query).get('copy_status', ['']) == [status])
                expect(page.locator('.navigator-advanced[open] .catalog-filter-panel')).to_be_visible()
                assert panel.evaluate('(node) => node === window.originalFilterPanel')
                assert panel.bounding_box()['y'] == position['y']
                assert panel.bounding_box()['x'] == position['x']
                expect(page.get_by_role('button', name='套用篩選')).to_have_count(0)
                expect(page.locator('select[name=copy_status]')).to_have_value(status)
                for name in ('video', 'album', 'missing'):
                    expect(page.locator(f"#item-{ids[name]}")).to_have_count(int(name in names))

            page.goto(f'http://127.0.0.1:{server.server_port}/navigator/?channel=video&source=bookmarks&ui={ui}')
            page.locator('.video-filters > summary').click()
            video_panel = page.locator('.video-filters[open]').element_handle()
            page.get_by_label('收錄狀態', exact=True).select_option('local_only')
            page.wait_for_url('**/*copy_status=local_only*')
            assert video_panel.evaluate('el => el.isConnected && el.open')
            expect(page.locator(f"#item-{ids['video']}")).to_be_visible()
            expect(page.locator('select[name=copy_status]')).to_have_value('local_only')
            browser.close()
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
