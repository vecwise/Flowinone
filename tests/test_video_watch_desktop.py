"""Real browser playback controls, timeline scrubbing, and watch recommendations."""

import json
import os
from contextlib import contextmanager
from pathlib import Path
import subprocess
from threading import Thread
from types import SimpleNamespace
from urllib.parse import parse_qs, quote, urlsplit

import pytest
from sqlalchemy import text
from werkzeug.serving import make_server

from src.flowinone.catalog.aliases import AliasService
from src.flowinone.catalog.browse import CatalogService
from src.flowinone.catalog.classification import ClassificationService, import_metadata
from src.flowinone.catalog.recommendation_activity import _decode
from src.flowinone.catalog.smart_collections import SmartCollectionService, empty_rules
from src.flowinone.catalog.sync import CatalogSyncService
from test_video_channel import channel_library, soup  # noqa: F401


@pytest.mark.parametrize('channel_library', ['video'], indirect=True)
def test_watch_browses_members_uploader_works_by_member_id(channel_library):
    playwright = pytest.importorskip('playwright.sync_api')
    app, database, _, _, _, _ = channel_library
    sync = CatalogSyncService(database)

    def add(conn, key, number, name=None, host='members.test', mode='general', tags=()):
        url = f'https://{host}/v/{key}.html'
        item_id = sync._upsert(
            conn, identity_key=f'video-{key}', source_kind='eagle', source_key=f'video-{key}',
            item_type='video', title=f'Uploader reference {key}', original_url=url,
            detail_uri=f'/EAGLE_video/video-{key}/', tags=[(mode, 'eagle'), *tags],
        )
        statuses = {'uploader_account': 'found'}
        values = {'uploader_account': {'kind': 'id', 'value': number}}
        if name:
            statuses['uploader_name'] = 'found'
            values['uploader_name'] = [name]
        description = json.dumps({'metadata': {'fieldCoverage': {
            'version': 1, 'statuses': statuses, 'values': values,
        }}})
        import_metadata(conn, item_id, source=f'eagle:video-{key}', description=description, url=url)
        return item_id

    with database.write_transaction() as conn:
        current = add(conn, 1, '42', '帳號暱稱', tags=[
            (f'觀察方向與作品分類 {i:02}', 'eagle') for i in range(16)
        ])
        renamed = add(conn, 2, '42', '更名後')
        unnamed = add(conn, 3, '42')
        add(conn, 4, '43', '帳號暱稱')
        other_site = add(conn, 5, '42', '帳號暱稱', host='elsewhere.test')
        add(conn, 6, '42', '帳號暱稱', mode='nsfw')

    client = app.test_client()
    other_site_page = soup(client, f'/watch/{other_site}/?source=eagle&mode=general')
    assert other_site_page.select_one('[data-video-uploader]') is None
    unnamed_page = soup(client, f'/watch/{unnamed}/?source=eagle&mode=general')
    assert 'Members 會員 #42' in unnamed_page.select_one('[data-video-uploader]').get_text()

    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(channel='chrome', headless=True)
            for width, ui in ((1280, 'baseline'), (1440, 'workbench')):
                page = browser.new_page(viewport={'width': width, 'height': 900})
                back = quote('/navigator/?channel=video&mode=general&source=eagle&q=old', safe='')
                for path in (f'/watch/{current}/', '/EAGLE_video/video-1/'):
                    assert page.goto(f'http://127.0.0.1:{server.server_port}{path}?return_to={back}&ui={ui}').ok
                    header = page.locator('.video-reading-header')
                    tags = header.get_by_role('navigation', name='標籤')
                    stage = page.locator('.media-reading-stage')
                    link = tags.get_by_role('link', name='同上傳者作品 · 帳號暱稱')
                    playwright.expect(link).to_be_visible()
                    playwright.expect(link).to_have_attribute('title', '帳號暱稱 · Members 會員 #42')
                    assert header.bounding_box()['y'] >= stage.bounding_box()['y'] + stage.bounding_box()['height']
                    assert tags.evaluate("el => new Set([...el.children].map(chip => chip.offsetTop)).size") == 1
                    assert tags.evaluate('el => el.scrollWidth > el.clientWidth')
                    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                    assert page.get_by_text('播放後會自動保存時間', exact=True).count() == 0
                    search = parse_qs(urlsplit(link.get_attribute('href')).query)
                    assert search['attribute'] == ['uploader_account=members.test:id:42']
                    assert search['source'] == ['eagle']
                    assert 'q' not in search
                    if review := os.environ.get('FLOWINONE_REVIEW_DIR'):
                        entry = 'legacy' if path.startswith('/EAGLE_video/') else 'watch'
                        page.screenshot(path=str(Path(review) / f'video-header-{entry}-{width}.png'))
                    if width == 1280:
                        tags.hover()
                        page.mouse.wheel(600, 0)
                        page.wait_for_function("document.querySelector('.video-reading-tags').scrollLeft > 0")
                        link.click()
                    else:
                        tags.get_by_role('link').last.focus()
                        assert tags.evaluate('el => el.scrollLeft > 0')
                        link.focus()
                        link.press('Enter')
                    playwright.expect(page.locator('#navigator-results-heading')).to_have_text('3 部影片')
                    cards = page.locator('[data-navigator-item]')
                    assert set(cards.evaluate_all('cards => cards.map(card => card.dataset.navigatorItem)')) == {
                        current, renamed, unnamed,
                    }
                page.close()
            browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=5)


@pytest.mark.parametrize('channel_library', ['video'], indirect=True)
def test_watch_ranks_people_series_and_topics_before_tags(channel_library):
    app, database, _, _, _, _ = channel_library
    sync = CatalogSyncService(database)

    def add(conn, key, title, *, source='local', url='', tags=()):
        return sync._upsert(conn, identity_key=key, source_kind=source, source_key=key,
                            item_type='video', title=title, original_url=url,
                            detail_uri='/video/example.mp4', tags=tags,
                            thumbnail_ref='/static/collection_general.svg')

    original = 'https://www.youtube.com/watch?v=M7lc1UVf-VE'
    with database.write_transaction() as conn:
        current = add(conn, 'series-1', 'Field Notes Episode 1', url=original,
                      tags=[('Botany', 'user'), ('Bookmarks Bar', 'folder'), ('Research', 'folder')])
        person = add(conn, 'person', 'Herbarium', url='https://www.youtube.com/watch?v=K5wI2Dk_qGI')
        duplicate = add(conn, 'person-duplicate', 'Herbarium copy', source='eagle',
                        url='https://youtu.be/K5wI2Dk_qGI', tags=[('Botany', 'user')])
        series = add(conn, 'series-2', 'Field Notes Episode 2')
        topic = add(conn, 'topic', 'Plant conservation')
        tag = add(conn, 'tag', 'Seed collection', tags=[('Botany', 'user')])
        current_copy = add(conn, 'current-copy', 'Field Notes Episode 1 download', url='https://youtu.be/M7lc1UVf-VE')
        folder = add(conn, 'folder', 'Unrelated file', tags=[('Bookmarks Bar', 'resource'), ('Research', 'folder')])
        folder_tag = add(conn, 'folder-tag', 'Folder only', tags=[('Botany', 'folder')])
        hidden = add(conn, 'hidden', 'Field Notes Episode 3')
        outside = add(conn, 'outside', 'Field Notes Episode 4', source='eagle')
        other_mode = add(conn, 'other-mode', 'Field Notes Episode 5', tags=[('nsfw', 'user')])

    classifications = ClassificationService(database)
    AliasService(database).save('people', 'A. Lee', 'Alex Lee')
    classifications.update(current, {'people': ['Alex Lee'], 'topics': ['Conservation']})
    classifications.update(person, {'people': ['A. Lee']})
    classifications.update(topic, {'topics': ['Conservation']})
    CatalogService(database).record_event(hidden, 'hide')

    client = app.test_client()
    back = quote('/navigator/?channel=video&source=local', safe='')
    page = soup(client, f'/watch/{current}/?return_to={back}')
    cards = page.select('[data-related-item]')
    assert [a['data-related-item'] for a in cards[:4]] == [person, series, topic, tag]
    assert [a.select_one('p').text for a in cards[:4]] == [
        '同人物', '同系列', '共同題材', '共同標籤：Botany',
    ]
    assert {a['data-related-item'] for a in cards}.isdisjoint(
        {current_copy, folder, folder_tag, hidden, outside, other_mode},
    )
    page = soup(client, f'/watch/{current}/')
    assert duplicate not in {a['data-related-item'] for a in page.select('[data-related-item]')}
    back = quote('/navigator/?channel=video&source=local&tags=Botany', safe='')
    page = soup(client, f'/watch/{current}/?return_to={back}')
    assert [a['data-related-item'] for a in page.select('[data-related-item]')] == [tag]

    with database.write_transaction() as conn:
        for index in range(8):
            add(conn, f'botany-{index}', f'Botany study {index}', tags=[('Botany', 'user')])
    page = soup(client, f'/watch/{current}/?return_to={back}')
    cards = page.select('#related [data-related-item]')
    assert len({a['data-related-item'] for a in cards}) == 9
    assert not page.select_one('[data-video-related-more]')


@pytest.mark.parametrize('channel_library', ['video'], indirect=True)
def test_related_collections_list_playlists_containing_this_video_in_scope(channel_library):
    app, database, _, _, _, _ = channel_library
    sync = CatalogSyncService(database)

    def add(conn, key, tags, *, kind='video', source='local'):
        return sync._upsert(conn, identity_key=key, source_kind=source, source_key=key,
                            item_type=kind, title=key, detail_uri=f'/video/{key}.mp4',
                            source_path=f'{key}.mp4' if source == 'local' else None, tags=[(tag, 'user') for tag in tags])

    with database.write_transaction() as conn:
        current = add(conn, 'River Survey Episode 1', ['botany', 'river-survey', 'pond', 'singleton'])
        episode = add(conn, 'River Survey Episode 2', ['river-survey'])
        pond = add(conn, 'Pond wildlife', ['pond'])
        add(conn, 'Botany field guide', ['botany', 'field-guide'])
        add(conn, 'Tidal flora', ['field-guide'])
        hidden = add(conn, 'Hidden river', ['pond'])
        add(conn, 'Pond illustration', ['pond'], kind='image')
        add(conn, 'Pond eagle', ['pond'], source='eagle')
        add(conn, 'Other mode', ['pond', 'nsfw'])
        conn.execute(text("""
            INSERT INTO catalog_series VALUES ('series-river', 'River Survey', 'video', 'episode', '2026-11-21')
        """))
        conn.execute(text("INSERT INTO catalog_series_members VALUES (:id, 'series-river', 0, :episode)"),
                     [{'id': current, 'episode': 1}, {'id': episode, 'episode': 2}])
    CatalogService(database).record_event(hidden, 'hide')

    smart = SmartCollectionService(database)
    smart.save('Field guide', 'general', '', {**empty_rules(), 'tags': ['field-guide']})
    current_list = smart.save('Pond collection', 'general', '', {**empty_rules(), 'tags': ['pond']})
    same_members = smart.save('Alternate river playlist', 'general', '', {**empty_rules(), 'tags': ['river-survey']})
    single = smart.save('Single video', 'general', '', {**empty_rules(), 'tags': ['singleton']})
    smart.save('Other mode', 'nsfw', '', {**empty_rules(), 'tags': ['pond']})

    client = app.test_client()
    back = quote('/navigator/?channel=video&mode=general&source=local', safe='')
    expected_members = {
        'series-river': [current, episode],
        current_list.key: [current, pond],
        same_members.key: [current, episode],
        single.key: [current],
    }
    for path in (f'/watch/{current}/', '/video/River%20Survey%20Episode%201.mp4'):
        page = soup(client, f'{path}?return_to={back}&ui=workbench')
        heading = page.select_one('#video-playlists-heading')
        assert heading.get_text() == 'Related Collections'
        assert heading.find_parent('article').select_one('#video-related-heading')
        playlists = page.select('.video-collection-list [data-related-playlist]')
        assert {card['data-related-playlist'] for card in playlists} == expected_members.keys()
        for card in playlists:
            key = card['data-related-playlist']
            members = expected_members[key]
            href = card['href']
            filters = parse_qs(urlsplit(href).query)
            assert filters['source'] == ['local']
            assert filters['channel'] == ['video'] and filters['mode'] == ['general']
            assert filters['ui'] == ['workbench']
            assert card.select_one('small').text == f'{len(members)} 部影片'
            destination = soup(client, href)
            ids = [node['data-navigator-item'] for node in destination.select('[data-navigator-item]')]
            assert set(ids) == set(members)
            if key == 'series-river':
                assert filters['sort'] == ['series_order']
                assert ids == members


@contextmanager
def watch_test_server(app, tmp_path, monkeypatch):
    clip = tmp_path / 'timeline.mp4'
    subprocess.run([
        'ffmpeg', '-loglevel', 'error', '-f', 'lavfi', '-i', 'testsrc2=size=160x90:rate=10',
        '-t', '20', '-c:v', 'libx264', '-g', '10', '-pix_fmt', 'yuv420p', '-movflags', '+faststart', str(clip),
    ], check=True)
    app.config['FLOWINONE_MEDIA_ROOTS'] = [str(tmp_path)]
    result = SimpleNamespace(source_url='/serve_video/' + quote(str(clip).lstrip('/')))
    monkeypatch.setattr('src.flowinone.catalog.api.get_video_details', lambda *args: ({}, result))
    monkeypatch.setattr('src.flowinone.catalog.api.get_eagle_video_details', lambda *args: ({}, result))

    def legacy_loader(key, *args):
        metadata = {'name': 'Reference video'}
        return metadata, {**metadata, 'relative_path': key, 'source_url': result.source_url,
                          'mime_type': 'video/mp4'}

    monkeypatch.setattr('src.flowinone.web.eagle.get_eagle_video_details', legacy_loader)
    monkeypatch.setattr('src.flowinone.web.media.get_video_details', legacy_loader)

    with make_server('127.0.0.1', 0, app, threaded=True) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f'http://127.0.0.1:{server.server_port}'
        finally:
            server.shutdown()
            thread.join(timeout=3)


@pytest.mark.parametrize('channel_library', ['video'], indirect=True)
@pytest.mark.parametrize('width', [1280, 1440])
def test_load_more_watch_recommendations(channel_library, tmp_path, monkeypatch, width):
    playwright = pytest.importorskip('playwright.sync_api')
    app, database, ids, *_ = channel_library
    anchor = ids['local-general-video']
    tag = 'pagination-botany'
    ClassificationService(database).replace_tags(anchor, [tag])
    sync = CatalogSyncService(database)

    def add(conn, number, *, source='local', tags=(tag,), original_number=None):
        key = f'plant-{number}'
        return sync._upsert(
            conn, identity_key=key, source_kind=source, source_key=key, item_type='video',
            title=f'Plant study {number}', detail_uri=f'/video/{key}.mp4',
            original_url=f'https://example.test/watch/{original_number or number}',
            tags=[(label, 'user') for label in tags], captured_at=f'2026-10-01T00:{number:02}:00',
            thumbnail_ref='/static/collection_general.svg',
        )

    with database.write_transaction() as conn:
        expected = {add(conn, number) for number in range(1, 43)}
        add(conn, 0, original_number=42)
        add(conn, 43, source='eagle')
        add(conn, 44, tags=())
        add(conn, 45, tags=(tag, 'nsfw'))

    back = f'/navigator/?channel=video&mode=general&source=local&tags={tag}#item-{anchor}'
    path = f'/watch/{anchor}/' if width == 1280 else '/video/Watch/local-general-video.mp4'
    path += '?return_to=' + quote(back, safe='')
    with watch_test_server(app, tmp_path, monkeypatch) as base, playwright.sync_playwright() as p:
        browser = p.chromium.launch(channel='chrome', headless=True)
        page = browser.new_page(viewport={'width': width, 'height': 900})
        assert page.goto(base + path).ok
        cards = page.locator('#related [data-related-item]')
        more = page.get_by_role('link', name='顯示更多', exact=True)

        def read_ids():
            return cards.evaluate_all('links => links.map(link => link.dataset.relatedItem)')

        def first_added_impression(response):
            if not response.url.endswith('/api/catalog/recommendation-activity'):
                return False
            activity = response.request.post_data_json
            if activity['action'] != 'impression':
                return False
            with app.app_context():
                return _decode(activity['token'])['rank'] == 21

        playwright.expect(cards).to_have_count(20)
        first_batch = read_ids()
        watch_url = page.url
        assert page.locator('.video-watch-back').get_attribute('href') == back
        more.scroll_into_view_if_needed()
        if review := os.environ.get('FLOWINONE_REVIEW_DIR'):
            page.screenshot(path=str(Path(review) / f'video-related-{width}.png'))

        if width == 1280:
            next_url = more.get_attribute('href')
            fallback = soup(app.test_client(), next_url)
            assert len(fallback.select('#related [data-related-item]')) == 20
            page.route('**/*related_page=2', lambda route: route.fulfill(status=503))
            more.click()
            playwright.expect(page.get_by_text('載入失敗，請再試一次。')).to_be_visible()
            playwright.expect(cards).to_have_count(20)
            page.unroute('**/*related_page=2')

        with page.expect_response(first_added_impression) as impression:
            if width == 1280:
                more.click()
            else:
                more.press('Enter')
            playwright.expect(cards).to_have_count(40)
            added = cards.nth(20)
            playwright.expect(added).to_be_focused()
            added.scroll_into_view_if_needed()
        assert impression.value.ok
        assert read_ids()[:20] == first_batch
        assert parse_qs(urlsplit(added.get_attribute('href')).query)['return_to'] == [back]
        if review := os.environ.get('FLOWINONE_REVIEW_DIR'):
            page.screenshot(path=str(Path(review) / f'video-related-appended-{width}.png'))

        more.press('Enter')
        playwright.expect(cards).to_have_count(42)
        playwright.expect(cards.nth(40)).to_be_focused()
        playwright.expect(more).to_have_count(0)
        assert set(read_ids()) == expected
        assert page.url == watch_url
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        browser.close()


@pytest.mark.parametrize('channel_library', ['video'], indirect=True)
@pytest.mark.parametrize(('width', 'ui', 'order'), [
    (1280, 'baseline', 'sort=title&reverse=1'),
    (1440, 'workbench', 'sort=relevance&q=Pond'),
])
def test_smart_playlist_manual_steps_and_original_return(channel_library, tmp_path, monkeypatch, width, ui, order):
    playwright = pytest.importorskip('playwright.sync_api')
    app, database, _, _, _, _ = channel_library
    sync = CatalogSyncService(database)
    with database.write_transaction() as conn:
        for title, source, kind, tags in (
            ('Pond A', 'local', 'video', ['pond']), ('Pond B', 'local', 'video', ['pond']),
            ('Pond C', 'local', 'video', ['pond']), ('Pond Hidden', 'local', 'video', ['pond']),
            ('Pond NSFW', 'local', 'video', ['pond', 'nsfw']), ('Pond Eagle', 'eagle', 'video', ['pond']),
            ('Pond Photo', 'local', 'image', ['pond']), ('Pond outside', 'local', 'video', []),
        ):
            item_id = sync._upsert(conn, identity_key=title, source_kind=source, source_key=title,
                                   item_type=kind, title=title, detail_uri='/video/example.mp4',
                                   tags=[(tag, 'user') for tag in tags])
            if title == 'Pond Hidden':
                hidden = item_id
    CatalogService(database).record_event(hidden, 'hide')
    collection = SmartCollectionService(database).save('Pond collection', 'general', '',
                                                        {**empty_rules(), 'tags': ['pond']})
    with watch_test_server(app, tmp_path, monkeypatch) as base, playwright.sync_playwright() as p:
        browser = p.chromium.launch(channel='chrome', headless=True)
        page = browser.new_page(viewport={'width': width, 'height': 900})
        page.goto(f'{base}/navigator/?channel=video&mode=general&source=local&target=collection:{collection.key}&{order}&ui={ui}')
        covers = page.locator('[data-gallery-view] .gallery-card-media')
        titles = [label.removeprefix('觀看 ') for label in
                  covers.evaluate_all('links => links.map(link => link.getAttribute("aria-label"))')]
        assert set(titles) == {'Pond A', 'Pond B', 'Pond C'}
        first, middle, last = (covers.nth(i) for i in range(3))
        paths = [urlsplit(cover.get_attribute('href')).path for cover in (first, middle, last)]
        middle.click()
        page.wait_for_url(f'**{paths[1]}**')
        nav = page.get_by_role('navigation', name='播放清單導覽')
        previous = nav.get_by_role('link', name='上一部')
        following = nav.get_by_role('link', name='下一部')
        video = page.locator('.video-watch-stage video')
        playwright.expect(nav).to_contain_text('第 2／3 部')
        cards = nav.locator('[data-playlist-video]')
        assert cards.locator('strong').all_text_contents() == titles
        assert cards.locator('img').count() == 3
        playwright.expect(nav.locator('[aria-current="true"] strong')).to_have_text(titles[1])
        assert urlsplit(cards.nth(2).get_attribute('href')).path == paths[2]
        playwright.expect(previous).to_be_in_viewport()
        playwright.expect(following).to_be_in_viewport()
        if review := os.environ.get('FLOWINONE_REVIEW_DIR'):
            page.screenshot(path=str(Path(review) / f'smart-playlist-{width}.png'))
        playwright.expect(page.get_by_role('slider', name='預覽時間軸')).to_be_enabled()
        page.keyboard.press('Space')
        playwright.expect(video).to_have_js_property('paused', False)
        page.keyboard.press('5')
        cards.nth(2).click()
        page.wait_for_url(f'**{paths[2]}**')
        playwright.expect(nav).to_contain_text('第 3／3 部')
        playwright.expect(nav.get_by_role('button', name='下一部')).to_be_disabled()
        playwright.expect(video).to_have_js_property('paused', True)
        previous.press('Enter')
        page.wait_for_url(f'**{paths[1]}**')
        playwright.expect(page.locator('[data-reading-status]')).to_contain_text('已回到 0:10')
        previous.press('Enter')
        page.wait_for_url(f'**{paths[0]}**')
        playwright.expect(nav).to_contain_text('第 1／3 部')
        playwright.expect(nav.get_by_role('button', name='上一部')).to_be_disabled()
        page.keyboard.press('Escape')
        page.wait_for_url('**/navigator/?**')
        playwright.expect(middle).to_be_focused()
        playwright.expect(middle).to_have_attribute('title', '看到 0:10')
        browser.close()


@pytest.mark.parametrize('channel_library', ['video'], indirect=True)
@pytest.mark.parametrize(('width', 'ui', 'source'), [
    (1280, 'baseline', 'local'),
    (1280, 'workbench', 'eagle'),
    (1440, 'baseline', 'eagle'),
    (1440, 'workbench', 'local'),
])
def test_watch_player_controls(channel_library, tmp_path, monkeypatch, width, ui, source):
    playwright = pytest.importorskip('playwright.sync_api')
    app, database, ids, _, _, _ = channel_library
    with watch_test_server(app, tmp_path, monkeypatch) as base:
        with playwright.sync_playwright() as p:
            # The desktop pointer can cancel a pending preview in headed Chrome.
            browser = p.chromium.launch(channel='chrome', headless=True)
            page = browser.new_page(viewport={'width': width, 'height': 900})
            requests = []
            page.on('request', lambda req: requests.append(req.method + ' ' + req.url))
            item_id = ids[f'{source}-general-video']
            page.goto(f'{base}/navigator/?channel=video&source={source}&ui={ui}')
            card = page.locator(f'[data-navigator-item="{item_id}"]')
            favorite = card.locator('.navigator-favorite')
            if favorite.get_attribute('aria-pressed') == 'false':
                playwright.expect(favorite).to_have_css('opacity', '0')
            card.hover()
            playwright.expect(favorite).to_have_css('opacity', '1')
            card.locator('.gallery-card-media').click()
            page.wait_for_url(f'**/watch/{item_id}/**')
            player = page.get_by_role('group', name='影片播放器')
            controls = player.locator('[data-video-controls]')
            video = player.locator('video')
            slider = page.get_by_role('slider', name='預覽時間軸')
            volume = player.get_by_role('slider', name='音量')
            playback_time = player.locator('[data-video-time]')
            seek_feedback = player.locator('[data-video-seek-feedback]')
            preview = page.locator('[data-timeline-tooltip]')
            frame = preview.locator('canvas')
            playwright.expect(page.locator('.video-metadata')).to_have_js_property('open', False)
            assert player.bounding_box()['width'] > width * .68
            playwright.expect(slider).to_be_enabled()
            page.keyboard.press('ArrowDown')
            playwright.expect(volume).to_have_value('0.95')
            page.keyboard.press('ArrowUp')
            playwright.expect(volume).to_have_value('1')
            page.keyboard.press('l')
            playwright.expect(playback_time).to_have_text('0:10 / 0:20')
            page.keyboard.press('j')
            playwright.expect(playback_time).to_have_text('0:00 / 0:20')
            assert not video.evaluate('v => v.controls')
            assert page.locator('.video-timeline video').count() == 0
            media_loads = sum(f'/items/{item_id}/video?' in request for request in requests)
            item_posts = sum(request.startswith('POST') and f'/items/{item_id}/' in request for request in requests)

            bounds = slider.bounding_box()
            x, y = bounds['x'], bounds['y'] + bounds['height'] / 2
            page.mouse.move(x + bounds['width'] * .62, y)
            playwright.expect(preview.locator('time')).to_have_text('0:12')
            playwright.expect(frame).to_be_visible(timeout=10000)
            first_frame = frame.evaluate('canvas => canvas.toDataURL()')
            if review := os.environ.get('FLOWINONE_REVIEW_DIR'):
                page.screenshot(path=str(Path(review) / f'video-timeline-{width}-{ui}.png'))
            page.mouse.move(x + bounds['width'] * .22, y)
            playwright.expect(preview.locator('time')).to_have_text('0:04')
            page.wait_for_function(
                "([canvas, first]) => !canvas.hidden && canvas.toDataURL() !== first",
                arg=[frame.element_handle(), first_frame], polling=50,
            )
            assert video.evaluate('v => v.currentTime === 0 && v.paused')
            assert sum(f'/items/{item_id}/video?' in request for request in requests) == media_loads + 1
            assert sum(request.startswith('POST') and f'/items/{item_id}/' in request for request in requests) == item_posts

            page.mouse.move(0, 0)
            playwright.expect(preview).to_be_hidden()
            page.mouse.click(x + bounds['width'] * .5, y)
            assert 9 < video.evaluate('v => v.currentTime') < 11
            slider.press('ArrowRight')
            playwright.expect(seek_feedback).to_have_text('+5 秒')
            assert 14 < video.evaluate('v => v.currentTime') < 16
            page.mouse.move(x + bounds['width'] * .75, y)
            page.mouse.down()
            page.mouse.move(x + bounds['width'] * .25, y, steps=5)
            page.mouse.up()
            assert 4 < video.evaluate('v => v.currentTime') < 6
            playwright.expect(seek_feedback).to_be_hidden()
            slider.press('Home')
            playwright.expect(slider).to_have_attribute('aria-valuetext', '0:00 ／ 0:20')
            playwright.expect(frame).to_be_visible()
            slider.press('Escape')
            playwright.expect(preview).to_be_hidden()
            playwright.expect(slider).to_be_focused()

            back = page.locator('.video-watch-back')
            back.focus()
            page.keyboard.press('l')
            playwright.expect(playback_time).to_have_text('0:10 / 0:20')
            page.get_by_role('heading', level=1).click()
            page.keyboard.press('j')
            playwright.expect(playback_time).to_have_text('0:00 / 0:20')
            playwright.expect(back).not_to_be_focused()
            playwright.expect(seek_feedback).to_have_text('−10 秒')
            playwright.expect(seek_feedback).to_be_hidden(timeout=2000)
            back.focus()
            page.keyboard.press('Tab')
            playwright.expect(player).to_be_focused()
            for key, elapsed, feedback in [
                ('ArrowLeft', '0:00', ''),
                ('L', '0:10', '+10 秒'),
                ('ArrowRight', '0:15', '+15 秒'),
                ('l', '0:20', '+20 秒'),
                ('ArrowRight', '0:20', '+20 秒'),
                ('j', '0:10', '−10 秒'),
                ('ArrowLeft', '0:05', '−15 秒'),
                ('j', '0:00', '−20 秒'),
            ]:
                page.keyboard.press(key)
                playwright.expect(playback_time).to_have_text(f'{elapsed} / 0:20')
                playwright.expect(seek_feedback).to_have_text(feedback)
            playwright.expect(seek_feedback).to_be_visible()
            playwright.expect(seek_feedback).to_have_attribute('data-direction', 'backward')
            if review:
                page.screenshot(path=str(Path(review) / f'video-seek-{width}-{ui}.png'))
            playwright.expect(seek_feedback).to_be_hidden(timeout=2000)
            page.keyboard.press('l')
            playwright.expect(seek_feedback).to_have_text('+10 秒')
            playwright.expect(seek_feedback).to_have_attribute('data-direction', 'forward')
            playwright.expect(seek_feedback).to_be_hidden(timeout=2000)
            page.keyboard.press('l')
            playwright.expect(seek_feedback).to_have_text('+10 秒')
            playwright.expect(playback_time).to_have_text('0:20 / 0:20')
            assert video.evaluate('v => v.paused')

            for digit in range(10):
                page.keyboard.press(str(digit))
                label = f'0:{digit * 2:02d}'
                playwright.expect(playback_time).to_have_text(f'{label} / 0:20')
                playwright.expect(seek_feedback).to_have_text(f'{digit * 10}% · {label}')
                assert video.evaluate('v => v.paused')
            page.keyboard.press('l')

            enter_fullscreen = player.get_by_role('button', name='全螢幕', exact=True)
            playwright.expect(enter_fullscreen).to_be_visible()
            page.keyboard.press('j')
            playwright.expect(playback_time).to_have_text('0:10 / 0:20')

            mute_button = player.get_by_role('button', name='靜音', exact=True)
            playwright.expect(mute_button).to_have_attribute('title', '靜音 (M)')
            volume.press('ArrowLeft')
            playwright.expect(volume).to_have_value('0.95')
            assert video.evaluate('v => v.volume') == pytest.approx(.95)
            slider.press('ArrowDown')
            playwright.expect(volume).to_have_value('0.9')
            volume.press('ArrowUp')
            playwright.expect(volume).to_have_value('0.95')
            playwright.expect(playback_time).to_have_text('0:10 / 0:20')
            page.locator('#media-reading-title').click()
            page.keyboard.down('m')
            page.keyboard.down('m')
            page.keyboard.up('m')
            unmute_button = player.get_by_role('button', name='取消靜音')
            playwright.expect(unmute_button).to_have_attribute('title', '取消靜音 (M)')
            playwright.expect(volume).to_have_value('0')
            assert video.evaluate('v => v.muted')
            unmute_button.click()
            playwright.expect(volume).to_have_value('0.95')
            assert not video.evaluate('v => v.muted')
            mute_button.click()
            page.keyboard.press('m')
            playwright.expect(volume).to_have_value('0.95')
            assert not video.evaluate('v => v.muted')

            settings = page.locator('#sidebar-toggle')
            settings.click()
            playwright.expect(settings).to_be_focused()
            page.keyboard.press('Space')
            pause = player.get_by_role('button', name='暫停', exact=True)
            playwright.expect(pause.locator('svg:visible')).to_have_count(1)
            playwright.expect(settings).to_have_attribute('aria-expanded', 'true')
            page.wait_for_function('v => v.currentTime > 10.2', arg=video.element_handle(), polling=50, timeout=5000)
            playwright.expect(page.locator('[data-reading-status]')).to_contain_text('已保存')
            with page.expect_response(lambda response: response.request.method == 'POST'
                                      and f'/items/{item_id}/progress' in response.url) as saved:
                page.keyboard.press('Space')
            assert saved.value.ok
            playwright.expect(player.get_by_role('button', name='播放', exact=True)).to_be_visible()
            assert video.evaluate('v => v.paused')
            saved_position = video.evaluate('v => v.currentTime')
            page.reload()
            page.wait_for_function(
                'position => Math.abs(document.querySelector(".video-watch-stage video").currentTime - position) < .1',
                arg=saved_position, polling=50, timeout=5000,
            )
            assert video.evaluate('v => v.paused')
            paused_scroll = page.evaluate('scrollY')
            page.keyboard.press('Space')
            playwright.expect(pause).to_be_visible()
            assert page.evaluate('scrollY') == paused_scroll
            playwright.expect(controls).to_have_css('opacity', '1')
            playwright.expect(controls).to_have_css('opacity', '0', timeout=5000)
            if review:
                page.screenshot(path=str(Path(review) / f'video-controls-idle-{width}-{ui}.png'))
            bounds = player.bounding_box()
            page.mouse.move(bounds['x'] + bounds['width'] / 2, bounds['y'] + bounds['height'] / 2)
            playwright.expect(controls).to_have_css('opacity', '1')
            playwright.expect(controls).to_have_css('opacity', '0', timeout=5000)
            page.keyboard.press('j')
            playwright.expect(seek_feedback).to_have_text('−10 秒')
            playwright.expect(controls).to_have_css('opacity', '1')
            page.keyboard.press('Space')
            playwright.expect(player.get_by_role('button', name='播放', exact=True)).to_be_visible()
            assert video.evaluate('v => v.paused')
            assert page.evaluate('scrollY') == paused_scroll
            with pytest.raises(playwright.TimeoutError):
                page.wait_for_function("document.querySelector('[data-controls-idle]')", timeout=3200)
            playwright.expect(controls).to_have_css('opacity', '1')

            search = page.get_by_role('combobox', name='搜尋所選來源的影片')
            search.press('j')
            search.press('k')
            search.press('l')
            search.press('Space')
            search.press('f')
            search.press('m')
            search.press('5')
            playwright.expect(search).to_have_value('jkl fm5')
            assert video.evaluate('v => v.paused')
            assert not video.evaluate('v => v.muted')
            player.get_by_role('button', name='播放這部影片', exact=True).click()
            playwright.expect(pause).to_be_visible()
            playwright.expect(player).to_be_focused()
            page.keyboard.press('k')
            playwright.expect(player.get_by_role('button', name='播放', exact=True)).to_be_visible()
            assert page.evaluate('document.documentElement.scrollWidth === document.documentElement.clientWidth')

            favorite = page.locator('.media-reading-actions .favorite-button')
            initial = source == 'local'
            playwright.expect(favorite).to_have_attribute('aria-pressed', str(initial).lower())
            favorite_url = '**' + favorite.get_attribute('data-favorite-url')
            page.route(favorite_url, lambda route: route.fulfill(status=503), times=1)
            favorite.click()
            error = page.locator('[data-favorite-error]')
            playwright.expect(error).to_be_visible()
            playwright.expect(favorite).to_have_attribute('aria-pressed', str(initial).lower())
            favorite.press('Enter')
            playwright.expect(error).to_be_hidden()
            playwright.expect(favorite).to_have_attribute('aria-pressed', str(not initial).lower())
            assert CatalogService(database).get(item_id)['favorite'] is not initial
            if review:
                page.screenshot(path=str(Path(review) / f'video-favorite-{width}-{ui}.png'))
            page.reload()
            playwright.expect(favorite).to_have_attribute('aria-pressed', str(not initial).lower())

            page.keyboard.press('Space')
            playwright.expect(pause).to_be_visible()
            page.keyboard.press('5')
            playwright.expect(seek_feedback).to_have_text('50% · 0:10')
            page.keyboard.press('Escape')
            page.wait_for_url('**/navigator/?**')
            cover = card.locator('.gallery-card-media')
            playwright.expect(cover).to_be_focused()
            playwright.expect(cover).to_have_attribute('title', '看到 0:10')

            legacy_path = (f'/EAGLE_video/{source}-general-video/' if source == 'eagle'
                           else f'/video/Watch/{source}-general-video.mp4')
            back = quote(f'/navigator/?scope=all&source={source}&sort=random', safe='')
            page.goto(f'{base}{legacy_path}?return_to={back}&ui={ui}')
            playwright.expect(slider).to_be_enabled()
            metadata = page.locator('.video-metadata')
            metadata.locator(':scope > summary').click()
            playwright.expect(metadata).to_have_js_property('open', True)
            metadata.locator(':scope > summary').press('Enter')
            playwright.expect(metadata).to_have_js_property('open', False)
            video.evaluate('v => {v.currentTime = 0}')
            player.focus()
            page.keyboard.press('l')
            playwright.expect(playback_time).to_have_text('0:10 / 0:20')
            page.keyboard.press('j')
            playwright.expect(playback_time).to_have_text('0:00 / 0:20')
            page.keyboard.press('k')
            playwright.expect(pause).to_be_visible()
            page.keyboard.press('k')
            playwright.expect(player.get_by_role('button', name='播放', exact=True)).to_be_visible()

            # A keyboard layout or IME can report a different label for the physical keys.
            def localized_key(target, key, code, *, composing=False):
                target.dispatch_event('keydown', {
                    'key': key, 'code': code, 'isComposing': composing,
                    'bubbles': True, 'cancelable': True,
                })

            localized_key(player, 'ㄠ', 'KeyL')
            playwright.expect(playback_time).to_have_text('0:10 / 0:20')
            localized_key(player, 'Process', 'KeyJ', composing=True)
            playwright.expect(playback_time).to_have_text('0:00 / 0:20')
            localized_key(player, 'Process', 'KeyK', composing=True)
            playwright.expect(pause).to_be_visible()
            localized_key(player, 'Spacebar', 'Space')
            playwright.expect(player.get_by_role('button', name='播放', exact=True)).to_be_visible()

            search = page.locator('#globalSearch')
            search.focus()
            position = video.evaluate('video => video.currentTime')
            localized_key(search, 'ㄠ', 'KeyL')
            localized_key(search, 'Process', 'KeyK', composing=True)
            assert video.evaluate('video => video.paused')
            assert video.evaluate('video => video.currentTime') == position
            browser.close()


@pytest.mark.parametrize('native', [
    pytest.param(False, id='fullscreen-api'),
    pytest.param(True, id='native', marks=pytest.mark.skipif(
        os.environ.get('FLOWINONE_REVIEW_HEADED') != '1',
        reason='Native fullscreen needs a desktop where Chrome grants the request')),
])
@pytest.mark.parametrize('channel_library', ['video'], indirect=True)
@pytest.mark.parametrize(('width', 'ui', 'source'), [
    (1280, 'baseline', 'local'),
    (1440, 'workbench', 'eagle'),
])
def test_watch_player_fullscreen(channel_library, tmp_path, monkeypatch, width, ui, source, native):
    playwright = pytest.importorskip('playwright.sync_api')
    app, _, ids, _, _, _ = channel_library
    item_id = ids[f'{source}-general-video']
    with watch_test_server(app, tmp_path, monkeypatch) as base:
        with playwright.sync_playwright() as p, p.chromium.launch(channel='chrome', headless=not native) as browser:
            page = browser.new_page(viewport={'width': width, 'height': 900})
            if not native:
                # Model the browser boundary only. The real player handles keys, focus and playback.
                page.add_init_script("""(() => {
                    let active = null;
                    Object.defineProperties(document, {
                        fullscreenEnabled: {value: true},
                        fullscreenElement: {get: () => active},
                    });
                    async function change(element) {
                        active = element;
                        document.dispatchEvent(new Event('fullscreenchange'));
                    }
                    Element.prototype.requestFullscreen = function () { return change(this); };
                    document.exitFullscreen = () => change(null);
                })()""")
            page.goto(f'{base}/watch/{item_id}/?ui={ui}')
            page.bring_to_front()
            player = page.get_by_role('group', name='影片播放器')
            playwright.expect(player.get_by_role('slider', name='預覽時間軸')).to_be_enabled()
            page.keyboard.press('l')
            page.keyboard.press('l')

            page.keyboard.press('f')
            exit_fullscreen = player.get_by_role('button', name='離開全螢幕')
            playwright.expect(exit_fullscreen).to_be_visible()
            assert player.evaluate('stage => document.fullscreenElement === stage')
            playwright.expect(player).to_be_focused()
            page.keyboard.press('m')
            playwright.expect(player.get_by_role('button', name='取消靜音')).to_be_visible()
            page.keyboard.press('m')
            playwright.expect(player.get_by_role('button', name='靜音', exact=True)).to_be_visible()
            exit_fullscreen.press('j')
            seek_feedback = player.locator('[data-video-seek-feedback]')
            playwright.expect(seek_feedback).to_be_visible()
            playwright.expect(seek_feedback).to_have_text('−10 秒')
            playwright.expect(player.locator('[data-video-time]')).to_have_text('0:10 / 0:20')

            # Keep the browser's trusted keypress for fullscreen while simulating the IME label.
            page.evaluate("""() => document.addEventListener('keydown', event => {
                Object.defineProperty(event, 'key', {value: 'Process'});
            }, {capture: true, once: true})""")
            page.keyboard.press('f')
            playwright.expect(player.get_by_role('button', name='全螢幕', exact=True)).to_be_visible()
            assert page.evaluate('document.fullscreenElement === null')

            watch_url = page.url
            page.keyboard.press('f')
            playwright.expect(exit_fullscreen).to_be_visible()
            page.keyboard.press('Escape')
            playwright.expect(player.get_by_role('button', name='全螢幕', exact=True)).to_be_visible()
            assert page.url == watch_url
            page.keyboard.press('Escape')
            page.wait_for_url('**/navigator/?**')


@pytest.mark.parametrize('channel_library', ['video'], indirect=True)
@pytest.mark.parametrize(('width','ui'), [(1280, 'baseline'), (1440, 'workbench')])
def test_same_face_candidates_show_tiers_and_seek_both_videos(channel_library, tmp_path, monkeypatch, width, ui):
    playwright = pytest.importorskip('playwright.sync_api')
    app, db, ids, _, library, _ = channel_library
    current = ids['eagle-general-video']
    other_mode = ids['eagle-nsfw-video']
    sync = CatalogSyncService(db)
    with db.write_transaction() as conn:
        peers = {}
        for tier in ('strong','review'):
            peers[tier] = sync._upsert(
                conn, identity_key=tier, source_kind='eagle', source_key=tier, item_type='video',
                title=tier, detail_uri=f'/EAGLE_video/{tier}/', tags=[('general','eagle')])
        for item, key in [(current,'eagle-general-video'),(other_mode,'eagle-nsfw-video'),*(
            (item,key) for key,item in peers.items())]:
            conn.execute(text("""INSERT INTO catalog_video_face_scans
                SELECT i.id,:library,o.source_key,
                    COALESCE(json_extract(o.metadata_json,'$.source_fingerprint'),
                             i.content_fingerprint,i.source_updated_at,''),'ready',96,32
                FROM catalog_items i JOIN catalog_origins o ON o.catalog_item_id=i.id
                WHERE i.id=:id AND o.source_kind='eagle' AND o.source_key=:key
            """), {'id':item,'library':library,'key':key})
        for tier, peer in {**peers,'other_mode':other_mode}.items():
            first, second = sorted((current,peer))
            values = [[4.25,9.5,.28],[6.25,12.5,.29]] if first == current else [[9.5,4.25,.28],[12.5,6.25,.29]]
            conn.execute(text("""INSERT INTO catalog_video_face_matches VALUES (:first,:second,:tier,:evidence)"""),
                         {'first':first,'second':second,'tier':'review' if tier=='other_mode' else tier,
                          'evidence':json.dumps(values)})
    with watch_test_server(app,tmp_path,monkeypatch) as base, playwright.sync_playwright() as p:
        browser = p.chromium.launch(channel='chrome',headless=True)
        page = browser.new_page(viewport={'width':width,'height':900})
        assert page.goto(f'{base}/watch/{current}/?source=eagle&mode=general&ui={ui}').ok
        page.locator('.video-metadata > summary').click()
        fold = page.locator('[data-video-face-candidates]')
        summary = fold.locator('summary')
        if width == 1280:
            summary.click()
        else:
            summary.press('Enter')
        playwright.expect(fold).to_have_attribute('open','')
        playwright.expect(fold.get_by_role('heading',name='強候選 · 1 部')).to_be_visible()
        playwright.expect(fold.get_by_role('heading',name='待複核 · 1 部')).to_be_visible()
        playwright.expect(fold.locator(f'[data-face-candidate="{other_mode}"]')).to_have_count(0)
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        strong = fold.locator(f'[data-face-candidate="{peers["strong"]}"]')
        strong.get_by_role('button',name='本片 00:04.250').press('Enter')
        time = 'seconds => Math.abs(document.querySelector(".video-watch-stage video").currentTime - seconds) < .08'
        page.wait_for_function(time,arg=4.25)
        first = strong.get_by_role('link',name='候選 00:09.500')
        assert parse_qs(urlsplit(first.get_attribute('href')).query)['source'] == ['eagle']
        first.click()
        page.wait_for_url(f'**/watch/{peers["strong"]}/?**')
        page.wait_for_function(time,arg=9.5)
        page.locator('.video-metadata > summary').press('Enter')
        page.locator('[data-video-face-candidates] summary').click()
        return_link = page.get_by_role('link',name='候選 00:04.250')
        playwright.expect(return_link).to_be_visible()
        return_link.press('Enter')
        page.wait_for_url(f'**/watch/{current}/?**')
        page.wait_for_function(time,arg=4.25)
        browser.close()


@pytest.mark.parametrize('channel_library', ['video'], indirect=True)
@pytest.mark.parametrize(('width', 'ui'), [(1280, 'baseline'), (1440, 'workbench')])
def test_watch_playlist_page_scroll_and_show_more(channel_library, tmp_path, monkeypatch, width, ui):
    playwright = pytest.importorskip('playwright.sync_api')
    app, database, *_ = channel_library
    sync = CatalogSyncService(database)
    with database.write_transaction() as conn:
        ids = [sync._upsert(
            conn, identity_key=title, source_kind='local', source_key=title, item_type='video',
            title=title, detail_uri=f'/video/{title}.mp4', tags=[('wetlands', 'user')],
            thumbnail_ref='/static/collection_general.svg',
        ) for title in (f'Wetlands {i:02}' for i in range(14))]
    back = '/navigator/?channel=video&mode=general&source=local&tags=wetlands&sort=title'
    with watch_test_server(app, tmp_path, monkeypatch) as base, playwright.sync_playwright() as p:
        browser = p.chromium.launch(channel='chrome', headless=True)
        page = browser.new_page(viewport={'width': width, 'height': 900})
        url = f'{base}/watch/{ids[1]}/?ui={ui}&return_to={quote(back, safe="")}'
        assert page.goto(url).ok
        rail = page.get_by_role('navigation', name='播放清單導覽')
        queue = rail.locator('ul')
        cards = queue.locator('[data-playlist-video]')
        more = rail.get_by_role('button', name='Show more')
        if review := os.environ.get('FLOWINONE_REVIEW_DIR'):
            page.screenshot(path=str(Path(review) / f'rail-{width}.png'))
        cards.first.hover()
        page.mouse.wheel(0, 450)
        page.wait_for_function('window.scrollY > 200', timeout=3000)
        assert queue.evaluate('el => el.scrollHeight <= el.clientHeight && !el.scrollTop')
        playwright.expect(cards).to_have_count(6)
        assert more.evaluate("el => getComputedStyle(el).borderTopWidth === '0px'")
        more.scroll_into_view_if_needed()
        if review:
            page.screenshot(path=str(Path(review) / f'rail-more-{width}.png'))
        page.route('**/*playlist_offset=6', lambda route: route.fulfill(status=503))
        more.click()
        playwright.expect(rail.get_by_role('status')).to_contain_text('載入失敗')
        page.unroute('**/*playlist_offset=6')
        more.click()
        playwright.expect(cards).to_have_count(12)
        playwright.expect(cards.nth(6)).to_be_focused()
        more.press('Enter')
        playwright.expect(cards).to_have_count(14)
        playwright.expect(more).to_have_count(0)
        assert cards.evaluate_all('els => els.map(el => el.dataset.playlistVideo)') == ids
        assert queue.evaluate('el => el.scrollHeight <= el.clientHeight')
        assert page.url == url
        cards.last.click()
        playwright.expect(rail.locator('[aria-current]')).to_have_attribute('data-playlist-video', ids[-1])
        playwright.expect(rail.locator('[aria-current]')).to_be_in_viewport()
        browser.close()
