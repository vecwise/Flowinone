"""Rank the first four and attribute real desktop media activity."""

from contextlib import contextmanager
import csv
import json
import subprocess
from threading import Thread
from types import SimpleNamespace
from urllib.parse import quote

import pytest
from sqlalchemy import text
from werkzeug.serving import make_server

from src.flowinone.catalog.album_detail import related_context
from src.flowinone.catalog.albums import album_source_key
from src.flowinone.catalog.aliases import AliasService
from src.flowinone.catalog.browse import CatalogService
from src.flowinone.catalog.classification import ClassificationService
from src.flowinone.catalog.query import CatalogQuery
from src.flowinone.catalog.reading import ReadingService
from src.flowinone.catalog.recommendation_tags import ALBUM_RANKING, ALBUM_TAGS_ONLY, BASELINE, WEIGHTED_TAGS
from src.flowinone.catalog.sync import CatalogSyncService
from src.flowinone.catalog.video_recommendations import related_videos
from test_eagle_albums import albums
from test_video_channel import channel_library


@pytest.fixture
def video_recommendations(channel_library):
    app, db, *_ = channel_library
    sync = CatalogSyncService(db)
    with db.write_transaction() as conn:
        def add(key, tags, day):
            return sync._upsert(conn, identity_key=key, source_kind='local', source_key=key,
                                item_type='video', title=key, detail_uri=f'/video/{key}.mp4',
                                tags=tags, captured_at=f'2026-11-{day:02}', duration_seconds=20)

        names = ('estuary', 'lichen', 'marsh', 'heath', 'conifers')
        anchor = add('Landscape', [(name, 'user') for name in names], 1)
        weak = [add(f'Weak {index}', [(name, 'resource')], 20 + index)
                for index, name in enumerate(names[:-1])]
        strong = add('Strong match', [('conifers', 'user')], 2)
    return app, db, anchor, weak, strong


@pytest.mark.parametrize('channel_library', ['video'], indirect=True)
def test_video_weighting_changes_top_four_and_keeps_legacy_baseline(video_recommendations):
    _, db, anchor, weak, strong = video_recommendations
    catalog = CatalogService(db)
    scope = CatalogQuery.create(channel='video', mode='general', sources=['local'])
    item = catalog.get(anchor)
    baseline = related_videos(catalog, item, scope, ranking=BASELINE)
    weighted = related_videos(catalog, item, scope, ranking=WEIGHTED_TAGS)
    assert [card['id'] for card in baseline] == weak[::-1]
    assert [card['id'] for card in weighted] == [strong, *weak[:0:-1]]
    assert weighted[0]['recommendation_reason'] == '共同標籤：conifers'


@pytest.fixture
def album_recommendations(albums):
    app, client, db, sync, catalog, _, folders, items, signature, _ = albums
    for name, hits, day in [('sparse', 1, 24), ('medium', 2, 23), ('solid', 3, 22), ('broad', 4, 21)]:
        folders[name] = {'name': f'Gallery {name}', 'parent_id': None, 'description': ''}
        for index in range(4):
            items.append({'id': f'{name}-{index}', 'name': f'{index}.jpg', 'media_type': 'image', 'ext': 'jpg',
                          'folders': [name], 'tags': ['conifers'] if index < hits else [],
                          'captured_at': f'2026-11-{day:02}'})
    assert sync.sync(['eagle'])['eagle']['status'] == 'complete'
    reading = ReadingService(db)
    ids = {key: reading.for_origin('eagle', album_source_key(signature, key))
           for key in ('work', 'sparse', 'medium', 'solid', 'broad')}
    ClassificationService(db).replace_tags(ids['work'], ['conifers'])
    return app, client, db, catalog, ids, reading


def test_album_ranks_by_distinct_visible_image_coverage(album_recommendations):
    app, _, db, catalog, ids, reading = album_recommendations
    scope = CatalogQuery.create(channel='album', mode='general', sources=['eagle'])
    with app.test_request_context():
        def first_four(ranking):
            return related_context(catalog, catalog.get(ids['work']), scope, None, None, ranking=ranking)['related'][:4]

        assert [book['id'] for book in first_four(BASELINE)] == [ids[key] for key in ('sparse', 'medium', 'solid', 'broad')]
        result = first_four(WEIGHTED_TAGS)
        assert [book['id'] for book in result] == [ids[key] for key in ('broad', 'solid', 'medium', 'sparse')]
        assert result[0]['recommendation_reason'] == '頁面共同標籤：conifers'
        catalog.record_event(reading.for_origin('eagle', 'solid-3'), 'hide')
        assert [book['id'] for book in first_four(WEIGHTED_TAGS)][:2] == [ids['solid'], ids['broad']]


def test_album_excludes_organization_and_site_evidence_but_keeps_filters(album_recommendations):
    app, _, db, catalog, ids, reading = album_recommendations
    anchor = ids['work']
    same_site = reading.for_origin('eagle', 'child-page')
    with db.engine.connect() as conn:
        same_site = conn.execute(text('SELECT album_id FROM catalog_album_members WHERE member_id=:id'),
                                 {'id': same_site}).scalar_one()
    noisy = ['示範論壇', '已整理示例', 'Photo Library', 'folder:分類', 'X']
    tags = ClassificationService(db)
    tags.replace_tags(anchor, noisy + ['conifers'])
    tags.replace_tags(same_site, noisy)
    tags.replace_tags(reading.for_origin('eagle', 'page-1'), ['示範論壇'])
    tags.replace_tags(reading.for_origin('eagle', 'child-page'), ['示範論壇'])
    AliasService(db).save('tag', '示範論壇', '論壇代稱')
    with db.write_transaction() as conn:
        conn.execute(text("UPDATE catalog_items SET original_url='https://photolibrary.example/story' WHERE id IN (:anchor,:other)"),
                     {'anchor': anchor, 'other': same_site})
        conn.execute(text("""INSERT INTO item_relations
            (source_item_id,target_item_id,relation_type,score,reason_json,algorithm_version,computed_at)
            VALUES(:anchor,:other,'metadata_similar',1,:reason,'metadata-v1','2026-11-27')"""),
            {'anchor': anchor, 'other': same_site, 'reason': '{"shared":["tag:已整理示例","word:photolibrary"]}'})
    scope = CatalogQuery.create(channel='album', mode='general', sources=['eagle'])
    with app.test_request_context():
        def related(ranking):
            return related_context(catalog, catalog.get(anchor), scope, None, None, ranking=ranking)['related']

        assert same_site in {book['id'] for book in related(WEIGHTED_TAGS)}
        assert [book['id'] for book in related(ALBUM_RANKING)] == [ids[key] for key in ('broad', 'solid', 'medium', 'sparse')]
        tags.replace_tags(anchor, noisy)
        assert not related(ALBUM_RANKING)
    for tag in noisy:
        assert same_site in catalog.matching_ids(CatalogQuery.create(channel='album', mode='general',
            sources=['eagle'], tags=[tag]), [same_site])
    assert same_site in catalog.matching_ids(CatalogQuery.create(channel='album', mode='general',
        sources=['eagle'], site_domain='photolibrary.example'), [same_site])


def test_album_title_fallback_uses_content_and_skips_mirrors_and_site_labels(album_recommendations):
    app, _, db, catalog, *_ = album_recommendations
    sync = CatalogSyncService(db)
    with db.write_transaction() as conn:
        def add(key, title, host='galleryhub.example'):
            return sync._upsert(conn, identity_key=key, source_kind='resources', source_key=key,
                                item_type='album', title=title, original_url=f'https://{host}/{key}',
                                detail_uri=f'https://{host}/{key}', tags=[('待整理', 'resource')])

        anchor = add('dance-anchor', '旅拍艷舞 Vol.01 - GalleryHub')
        dance = add('dance-match', 'Outdoor dance practice', host='work.example')
        add('dance-mirror', '旅拍艷舞 Vol.01')
        add('dance-comic', '跳舞漫畫第 15 話')
        noise_anchor = add('noise-anchor', 'GalleryHub [已整理示例] - 待整理')
        add('noise-other', 'GalleryHub [已整理示例] - 待整理 Vol.04')
        portal_anchor = add('portal-anchor', 'galleryhub.example · fotos-de-sexo-de-aria-vale-12456')
        add('portal-other', 'Talia Fotos, Imagens de Sexo #87921 - GalleryHub')
        add('portal-mirror', 'Aria Vale Fotos, Imagens de Sexo #12456 - GalleryHub')
        comic_anchor = add('comic-anchor', '[青井奈都子] 朝露物語 (コミック Mate legend Vol.41)')
        comic_match = add('comic-match', '[青井奈都子] 午後物語 (コミック Mate legend Vol.50)')
        add('comic-unrelated', '[田野奈緒子] 港町物語 (コミック Mate legend Vol.59)')
        translated_anchor = add('translated-anchor', '[林田梨花] 山上的來信 [星河汉化组]')
        add('translated-other', '[江口來未] 海底的郵箱 [星河汉化组]')
        translated_author = add('translated-author', '[林田梨花] 秋天的車站 [森林個人翻譯]')
        series_anchor = add('series-anchor', '山間天文觀測（三）（林田攝影）')
        duplicate = add('series-duplicate', '山間天文觀測(03) - 紀實圖集 - MirrorHub', host='mirrorhub.example')
        previous = add('series-previous', '山間天文觀測（二）')
        previous_mirror = add('series-previous-mirror', '山間天文觀測(02) - MirrorHub', host='mirrorhub.example')

    scope = CatalogQuery.create(channel='album', mode='general', sources=['resources'])
    with app.test_request_context():
        def recommendations(item_id, ranking):
            return related_context(catalog, catalog.get(item_id), scope, None, None, ranking=ranking)['related']

        assert not recommendations(anchor, ALBUM_TAGS_ONLY)
        result = recommendations(anchor, ALBUM_RANKING)
        assert [(entry['id'], entry['recommendation_reason']) for entry in result] == [(dance, '標題線索：舞蹈')]
        assert not recommendations(noise_anchor, ALBUM_RANKING)
        assert not recommendations(portal_anchor, ALBUM_RANKING)
        assert [entry['id'] for entry in recommendations(comic_anchor, ALBUM_RANKING)] == [comic_match]
        assert [entry['id'] for entry in recommendations(translated_anchor, ALBUM_RANKING)] == [translated_author]
        numbered = recommendations(series_anchor, ALBUM_RANKING)
        assert len(numbered) == 1 and numbered[0]['id'] in {previous, previous_mirror}
        for book in (series_anchor, duplicate, previous, previous_mirror):
            ClassificationService(db).replace_tags(book, ['深空天文'])
        weighted = recommendations(series_anchor, ALBUM_RANKING)
        assert len(weighted) == 1 and weighted[0]['id'] in {previous, previous_mirror}
        assert weighted[0]['recommendation_reason'] == '共同標籤：深空天文'


def test_top_four_cli_exports_blind_pairs_and_accepts_grades(album_recommendations, tmp_path):
    app, *_ = album_recommendations
    review = tmp_path / 'review.csv'
    args = ['catalog-compare-recommendations', '--samples', '2', '--seed', '3']
    runner = app.test_cli_runner()
    result = runner.invoke(args=args + ['--review-sheet', str(review)])
    assert result.exit_code == 0, result.output
    album = json.loads(result.output)['album']
    assert album['anchors'] == 2 and all(name in album for name in (WEIGHTED_TAGS, ALBUM_TAGS_ONLY, ALBUM_RANKING))
    with review.open(newline='') as handle:
        reader = csv.DictReader(handle)
        assert 'ranking' not in reader.fieldnames and 'rank' not in reader.fieldnames
        rows = [{**row, 'grade': '1'} for row in reader]
    assert rows
    with review.open('w', newline='') as handle:
        writer = csv.DictWriter(handle, fieldnames=rows[0])
        writer.writeheader()
        writer.writerows(rows)
    result = runner.invoke(args=args + ['--judgments', str(review)])
    assert result.exit_code == 0, result.output
    report = json.loads(result.output)
    assert report['labels'] == 'human'
    assert report['album']['anchors_with_positive_label'] == len({
        row['anchor_id'] for row in rows if row['media'] == 'album'
    }) > 0


@contextmanager
def browser_page(app, width):
    playwright = pytest.importorskip('playwright.sync_api')
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with playwright.sync_playwright() as driver:
            browser = driver.chromium.launch(channel='chrome')
            try:
                yield browser.new_page(viewport={'width': width, 'height': 900}), f'http://127.0.0.1:{server.server_port}'
            finally:
                browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=3)


def _activity(response, action):
    return (response.url.endswith('/api/catalog/recommendation-activity') and response.status == 204
            and response.request.post_data_json['action'] == action)


@pytest.mark.parametrize('channel_library', ['video'], indirect=True)
def test_video_exposure_and_playing_clock_ignore_seek(video_recommendations, tmp_path, monkeypatch):
    app, db, anchor, _, strong = video_recommendations
    clip = tmp_path / 'playback.mp4'
    subprocess.run(['ffmpeg', '-loglevel', 'error', '-f', 'lavfi', '-i', 'testsrc2=size=160x90:rate=10',
                    '-t', '20', '-c:v', 'libx264', '-g', '10', '-pix_fmt', 'yuv420p', '-movflags', '+faststart',
                    str(clip)], check=True)
    app.config['FLOWINONE_MEDIA_ROOTS'] = [str(tmp_path)]
    option = SimpleNamespace(source_url='/serve_video/' + quote(str(clip).lstrip('/')))
    monkeypatch.setattr('src.flowinone.catalog.api.get_video_details', lambda *args: ({}, option))
    with browser_page(app, 1280) as (page, base):
        assert page.goto(f'{base}/watch/{anchor}/?source=local').ok
        card = page.locator(f'#related [data-related-item="{strong}"]')
        with page.expect_response(lambda response: _activity(response, 'impression')):
            card.scroll_into_view_if_needed()
        with page.expect_response(lambda response: _activity(response, 'open')):
            card.click()
        video = page.locator('video')
        page.wait_for_function('document.querySelector("video").readyState >= 2')
        video.evaluate('element => { element.currentTime = 12; }')
        page.wait_for_function('!document.querySelector("video").seeking')
        video.evaluate('element => element.play()')
        page.wait_for_function('document.querySelector("video").currentTime > 13.5')
        with page.expect_response(lambda response: _activity(response, 'video')):
            video.evaluate('element => element.pause()')
    with db.engine.connect() as conn:
        row = conn.execute(text('''SELECT * FROM catalog_recommendation_activity
            WHERE anchor_id=:anchor AND item_id=:strong'''), {'anchor': anchor, 'strong': strong}).mappings().one()
        assert row['rank'] == 1 and row['ranking'] == WEIGHTED_TAGS
        assert row['impression_at'] and row['opened_at'] and row['observable']
        assert 1 <= row['video_seconds'] < 4
        assert row['video_duration'] == pytest.approx(20)


def test_album_deferred_exposure_and_distinct_pages(album_recommendations, monkeypatch):
    app, client, db, _, ids, reading = album_recommendations
    monkeypatch.setattr(CatalogService, 'has_large_inventory', lambda self: True)
    with browser_page(app, 1440) as (page, base):
        page.route('**/catalog/items/*/image?*', lambda route: route.fulfill(
            content_type='image/svg+xml', body='<svg xmlns="http://www.w3.org/2000/svg" width="320" height="240"/>'))
        assert page.goto(f'{base}/albums/{ids["work"]}/?source=eagle').ok
        with db.engine.connect() as conn:
            assert conn.exec_driver_sql('SELECT count(*) FROM catalog_recommendation_activity').scalar() == 0
        card = page.locator(f'[data-related-album="{ids["broad"]}"]')
        with page.expect_response(lambda response: _activity(response, 'impression')):
            page.get_by_role('link', name='接著看 ↓').click()
            card.scroll_into_view_if_needed()
        token = card.get_attribute('data-recommendation-token')
        with page.expect_response(lambda response: _activity(response, 'open')):
            card.press('Enter')
        with page.expect_response(lambda response: _activity(response, 'page')):
            page.get_by_role('button', name='從第一張看').click()
        with page.expect_response(lambda response: _activity(response, 'page')):
            page.keyboard.press('ArrowRight')
        page.keyboard.press('Escape')
    endpoint = '/api/catalog/recommendation-activity'
    event = {'action': 'page', 'session_id': 'a' * 32, 'token': token,
             'member_id': reading.for_origin('eagle', 'sparse-0')}
    assert client.post(endpoint, json=event).status_code == 404
    assert client.post(endpoint, json={**event, 'token': token + 'tampered'}).status_code == 400
    event['member_id'] = reading.for_origin('eagle', 'broad-0')
    for _ in range(2):
        assert client.post(endpoint, json=event).status_code == 204
    with db.engine.connect() as conn:
        row = conn.execute(text('''SELECT r.*, (SELECT count(*) FROM catalog_recommendation_pages p
            WHERE p.batch_id=r.batch_id AND p.rank=r.rank) AS pages
            FROM catalog_recommendation_activity r WHERE r.anchor_id=:anchor AND r.item_id=:book'''),
            {'anchor': ids['work'], 'book': ids['broad']}).mappings().one()
        assert row['rank'] == 1 and row['album_size'] == 4 and row['pages'] == 2
        assert row['ranking'] == ALBUM_RANKING
        assert row['impression_at'] and row['opened_at']
