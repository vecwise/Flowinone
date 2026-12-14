"""Real browser playback controls, timeline scrubbing, and watch recommendations."""

import os
from pathlib import Path
import subprocess
from threading import Thread
from types import SimpleNamespace
from urllib.parse import quote

import pytest
from werkzeug.serving import make_server

from src.flowinone.catalog.aliases import AliasService
from src.flowinone.catalog.browse import CatalogService
from src.flowinone.catalog.classification import ClassificationService
from src.flowinone.catalog.sync import CatalogSyncService
from test_video_channel import channel_library, soup  # noqa: F401


@pytest.mark.parametrize('channel_library', ['video'], indirect=True)
def test_watch_ranks_people_series_and_topics_before_tags(channel_library):
    app, database, _, _, _, _ = channel_library
    sync = CatalogSyncService(database)

    def add(conn, key, title, *, source='local', url='', tags=()):
        return sync._upsert(conn, identity_key=key, source_kind=source, source_key=key,
                            item_type='video', title=title, original_url=url,
                            detail_uri='/video/example.mp4', tags=tags,
                            thumbnail_ref='/static/collection_non_h.svg')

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
        other_mode = add(conn, 'other-mode', 'Field Notes Episode 5', tags=[('h', 'user')])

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
    assert [a.select_one('small').text for a in cards[:4]] == [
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

    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with playwright.sync_playwright() as p:
            # Some Chrome versions deny element fullscreen in headless mode.
            headed = os.environ.get('FLOWINONE_REVIEW_HEADED') == '1'
            browser = p.chromium.launch(channel='chrome', headless=not headed)
            page = browser.new_page(viewport={'width': width, 'height': 900})
            requests = []
            page.on('request', lambda req: requests.append(req.method + ' ' + req.url))
            item_id = ids[f'{source}-non-h-video']
            base = f'http://127.0.0.1:{server.server_port}'
            page.goto(f'{base}/navigator/?channel=video&source={source}&ui={ui}')
            card = page.locator(f'[data-navigator-item="{item_id}"]')
            playwright.expect(card.locator('.navigator-favorite')).to_have_css('opacity', '1')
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
            playwright.expect(frame).to_be_visible(timeout=10000)
            playwright.expect(preview.locator('time')).to_have_text('0:12')
            first_frame = frame.evaluate('canvas => canvas.toDataURL()')
            if review := os.environ.get('FLOWINONE_REVIEW_DIR'):
                page.screenshot(path=str(Path(review) / f'video-timeline-{width}-{ui}.png'))
            page.mouse.move(x + bounds['width'] * .22, y)
            playwright.expect(preview.locator('time')).to_have_text('0:04')
            page.wait_for_function("first => {const c = document.querySelector('.video-timeline canvas'); return !c.hidden && c.toDataURL() !== first;}", arg=first_frame)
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

            enter_fullscreen = player.get_by_role('button', name='全螢幕', exact=True)
            playwright.expect(enter_fullscreen).to_be_visible()
            if headed:
                page.bring_to_front()
                player.evaluate('stage => stage.blur()')
                page.keyboard.press('f')
                exit_fullscreen = player.get_by_role('button', name='離開全螢幕')
                playwright.expect(exit_fullscreen).to_be_visible()
                assert player.evaluate('stage => document.fullscreenElement === stage')
                playwright.expect(player).to_be_focused()
                exit_fullscreen.press('j')
                playwright.expect(seek_feedback).to_be_visible()
                playwright.expect(seek_feedback).to_have_text('−10 秒')
                page.keyboard.press('F')
                playwright.expect(enter_fullscreen).to_be_visible()
                assert page.evaluate('document.fullscreenElement === null')
            else:
                page.keyboard.press('j')
            playwright.expect(playback_time).to_have_text('0:10 / 0:20')

            player.get_by_role('button', name='靜音', exact=True).click()
            assert video.evaluate('v => v.muted')
            player.get_by_role('button', name='取消靜音').click()
            assert not video.evaluate('v => v.muted')
            volume.press('ArrowLeft')
            playwright.expect(volume).to_have_value('0.95')
            assert video.evaluate('v => v.volume') == pytest.approx(.95)
            slider.press('ArrowDown')
            playwright.expect(volume).to_have_value('0.9')
            volume.press('ArrowUp')
            playwright.expect(volume).to_have_value('0.95')
            playwright.expect(playback_time).to_have_text('0:10 / 0:20')

            settings = page.locator('.app-settings > summary')
            settings.click()
            playwright.expect(settings).to_be_focused()
            page.keyboard.press('k')
            pause = player.get_by_role('button', name='暫停', exact=True)
            playwright.expect(pause.locator('svg:visible')).to_have_count(1)
            page.wait_for_function('v => v.currentTime > 10.2', arg=video.element_handle(), polling=50, timeout=5000)
            playwright.expect(page.locator('[data-reading-status]')).to_contain_text('已保存')
            with page.expect_response(lambda response: response.request.method == 'POST'
                                      and f'/items/{item_id}/progress' in response.url) as saved:
                page.keyboard.press('k')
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
            playwright.expect(search).to_have_value('jkl f')
            assert video.evaluate('v => v.paused')
            video.click()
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
            favorite.press('Space')
            playwright.expect(error).to_be_hidden()
            playwright.expect(favorite).to_have_attribute('aria-pressed', str(not initial).lower())
            assert CatalogService(database).get(item_id)['favorite'] is not initial
            if review:
                page.screenshot(path=str(Path(review) / f'video-favorite-{width}-{ui}.png'))
            page.reload()
            playwright.expect(favorite).to_have_attribute('aria-pressed', str(not initial).lower())

            legacy_path = (f'/EAGLE_video/{source}-non-h-video/' if source == 'eagle'
                           else f'/video/Watch/{source}-non-h-video.mp4')
            back = quote(f'/navigator/?scope=all&source={source}&sort=random', safe='')
            page.goto(f'{base}{legacy_path}?return_to={back}&ui={ui}')
            playwright.expect(slider).to_be_enabled()
            metadata = page.locator('.video-metadata')
            playwright.expect(metadata).to_have_js_property('open', False)
            metadata.locator(':scope > summary').press('Enter')
            playwright.expect(metadata).to_have_js_property('open', True)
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

            # A keyboard layout or IME can report a different character for J/K/L.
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
            localized_key(player, 'Process', 'KeyK', composing=True)
            playwright.expect(player.get_by_role('button', name='播放', exact=True)).to_be_visible()

            search = page.locator('#globalSearch')
            search.focus()
            position = video.evaluate('video => video.currentTime')
            localized_key(search, 'ㄠ', 'KeyL')
            localized_key(search, 'Process', 'KeyK', composing=True)
            assert video.evaluate('video => video.paused')
            assert video.evaluate('video => video.currentTime') == position
            browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=3)
