"""Real browser timeline scrubbing and watch-page recommendation regressions."""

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
def test_native_video_timeline(channel_library, tmp_path, monkeypatch, width, ui, source):
    playwright = pytest.importorskip('playwright.sync_api')
    app, _, ids, _, _, _ = channel_library
    clip = tmp_path / 'timeline.mp4'
    subprocess.run([
        'ffmpeg', '-loglevel', 'error', '-f', 'lavfi', '-i', 'testsrc2=size=160x90:rate=10',
        '-t', '20', '-c:v', 'libx264', '-pix_fmt', 'yuv420p', str(clip),
    ], check=True)
    app.config['FLOWINONE_MEDIA_ROOTS'] = [str(tmp_path)]
    result = SimpleNamespace(source_url='/serve_video/' + quote(str(clip).lstrip('/')))
    monkeypatch.setattr('src.flowinone.catalog.api.get_video_details', lambda *args: ({}, result))
    monkeypatch.setattr('src.flowinone.catalog.api.get_eagle_video_details', lambda *args: ({}, result))

    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(channel='chrome', headless=True)
            page = browser.new_page(viewport={'width': width, 'height': 900})
            requests = []
            page.on('request', lambda req: requests.append(req.method + ' ' + req.url))
            item_id = ids[f'{source}-non-h-video']
            page.goto(f'http://127.0.0.1:{server.server_port}/watch/{item_id}/?ui={ui}')
            video = page.locator('.video-watch-stage video')
            slider = page.get_by_role('slider', name='預覽時間軸')
            preview = page.locator('[data-timeline-tooltip]')
            frame = preview.locator('canvas')
            playwright.expect(slider).to_be_enabled()
            playwright.expect(video).to_have_attribute('controls', '')
            assert page.locator('.video-timeline video').count() == 0
            media_loads = sum(f'/items/{item_id}/video?' in request for request in requests)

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
            assert not any(request.startswith('POST') and f'/items/{item_id}/' in request for request in requests)

            page.mouse.move(0, 0)
            playwright.expect(preview).to_be_hidden()
            page.mouse.click(x + bounds['width'] * .5, y)
            assert 9 < video.evaluate('v => v.currentTime') < 11
            slider.press('ArrowRight')
            assert 14 < video.evaluate('v => v.currentTime') < 16
            slider.press('Home')
            playwright.expect(slider).to_have_attribute('aria-valuetext', '0:00 ／ 0:20')
            playwright.expect(frame).to_be_visible()
            slider.press('Escape')
            playwright.expect(preview).to_be_hidden()
            playwright.expect(slider).to_be_focused()
            assert page.evaluate('document.documentElement.scrollWidth === innerWidth')
            browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=3)
