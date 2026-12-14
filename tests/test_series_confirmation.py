"""Confirming exclusive series membership and opening the numbered readers."""

import os
from pathlib import Path
from threading import Thread
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup
import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from werkzeug.datastructures import MultiDict
from werkzeug.serving import make_server

from src.flowinone.catalog.browse import CatalogService
from src.flowinone.catalog.collections import get_collection
from src.flowinone.catalog.series import SeriesChanged, SeriesService
from src.flowinone.catalog.series_preview import preview_series
from test_eagle_albums import albums  # noqa: F401
from test_series_preview import library  # noqa: F401


MANAGE = '/library/series-preview/'


def _form(client, name):
    response = client.get(MANAGE)
    assert response.status_code == 200
    page = BeautifulSoup(response.data, 'html.parser')
    group = next(group for group in page.select('.series-preview-group') if group.h2.text == name)
    form = group.select_one('form')
    return MultiDict((field['name'], field.get('value', '')) for field in form.select('input')
                     if field.get('type') != 'checkbox' or field.has_attr('checked'))


def test_confirmation_is_explicit_atomic_idempotent_and_extendable(library):
    app, db, add = library
    ep1 = add('one', 'Field Notes Episode 1')
    ep2 = add('two', 'Field Notes Episode 2')
    ep10 = add('ten', 'Field Notes Episode 10')
    client = app.test_client()
    data = _form(client, 'Field Notes')
    service = SeriesService(db)
    assert not service.review()[1]

    assert client.post(MANAGE, data={'candidate': data['candidate']}).status_code == 403
    data.setlist('item_id', [ep1])
    assert client.post(MANAGE, data=data).status_code == 400
    assert not service.review()[1]
    data.setlist('item_id', [ep1, ep2, 'other-candidate-item'])
    assert client.post(MANAGE, data=data).status_code == 400
    assert not service.review()[1]
    data.setlist('item_id', [ep1, ep2])
    response = client.post(MANAGE, data=data)
    assert response.status_code == 303
    assert client.post(MANAGE, data=data).status_code == 303
    unconfirmed, saved = service.review()
    entry, = saved
    key = entry['id']
    assert entry['total'] == 2
    assert get_collection(key, db).label == 'Field Notes'
    assert unconfirmed[0]['confirmed']['id'] == key
    data.setlist('item_id', [ep2, ep10])
    assert client.post(MANAGE, data=data).status_code == 409
    assert service.review()[1][0]['total'] == 2
    updated = _form(client, 'Field Notes')
    assert updated['series_id'] == key and updated.getlist('item_id') == [ep10]
    assert client.post(MANAGE, data=updated).status_code == 303
    empty, saved = service.review()
    assert empty == []
    assert [(row['id'], row['total']) for row in saved] == [(key, 3)]


def test_reclassification_and_competing_series_cannot_move_confirmed_works(library):
    _app, db, add = library
    first = add('n1', 'Night Episode 1')
    second = add('n2', 'Night Episode 2')
    third = add('d1', 'Day Episode 3')
    fourth = add('d2', 'Day Episode 4')
    service = SeriesService(db)
    groups = {group['name']: group for group in preview_series(db)}
    night = service.confirm(groups['Night']['key'], [first, second], '')
    with db.write_transaction() as conn:
        conn.execute(text("UPDATE catalog_items SET title='Day Episode 1' WHERE id=:id"), {'id': first})
    with pytest.raises(SeriesChanged, match='候選資料已變更'):
        service.confirm(groups['Night']['key'], [first, second], '')
    # A fresh candidate with the renamed work can only extend its existing series.
    day, = preview_series(db)
    with pytest.raises(SeriesChanged, match='系列歸屬已變更'):
        service.confirm(day['key'], [third, fourth], '')
    with db.write_transaction() as conn:
        other = 'series-test'
        conn.execute(text("""INSERT INTO catalog_series VALUES (:id,'Day','video','episode','2026-11-21')"""),
                     {'id': other})
        conn.execute(text("INSERT INTO catalog_series_members VALUES (:id,:series,0,4)"),
                     {'id': fourth, 'series': other})
    with pytest.raises(SeriesChanged, match='不同已確認系列'):
        service.confirm(day['key'], [third], night)
    with pytest.raises(IntegrityError), db.write_transaction() as conn:
        conn.execute(text("INSERT INTO catalog_series_members VALUES (:id,:series,0,1)"),
                     {'id': first, 'series': other})
    assert {row['id']: row['total'] for row in service.review()[1]} == {night: 2, other: 1}


def test_duplicate_episode_versions_skip_to_a_distinct_visible_episode(library, monkeypatch):
    app, db, add = library
    first = add('v1', 'Field Notes Episode 1')
    original = add('v2', 'Field Notes Episode 2')
    copy = add('copy', 'Field Notes Episode 2 re-release')
    third = add('v3', 'Field Notes Episode 3')
    last = add('v10', 'Field Notes Episode 10')
    client = app.test_client()
    form = _form(client, 'Field Notes')
    assert set(form.getlist('item_id')) == {first, third, last}
    form.setlist('item_id', [first, original, copy, third, last])
    assert client.post(MANAGE, data=form).status_code == 303
    CatalogService(db).record_event(third, 'hide')
    monkeypatch.setattr('src.flowinone.web.common.is_eagle_available', lambda: False)
    for detail_id in (original, copy):
        response = client.get(f'/watch/{detail_id}/?source=local')
        assert response.status_code == 200
        detail = BeautifulSoup(response.data, 'html.parser')
        region = detail.select_one('.series-navigation')
        assert first in detail.select_one('.video-watch-sidebar [rel="prev"]')['href']
        assert last in detail.select_one('.video-watch-sidebar [rel="next"]')['href']
        assert 'Field Notes Episode 3' not in region.get_text()
        assert len(region.select('ol li')) == 4


@pytest.mark.parametrize(('width', 'ui'), [(1280, 'baseline'), (1440, 'workbench')])
def test_confirmed_series_desktop_collection_and_both_readers(albums, width, ui):
    playwright = pytest.importorskip('playwright.sync_api')
    app, _client, db, sync, _catalog, _source, folders, items, _signature, _calls = albums
    folders['work']['name'] = '星海 第一卷'
    folders['child']['name'] = '星海 第三卷'
    folders['tenth'] = {'name': '星海 第十卷', 'parent_id': 'parent', 'description': ''}
    items.append({'id': 'tenth-cover', 'name': '1.jpg', 'folders': ['tenth'], 'media_type': 'image'})
    assert sync.sync(['eagle'])['eagle']['status'] == 'complete'
    with db.write_transaction() as conn:
        for number in (10, 2, 1):
            sync._upsert(conn, identity_key=f'note-{number}', source_kind='local', source_key=f'note-{number}',
                         item_type='video', title=f'Field Notes Episode {number}', detail_uri='/video/example.mp4',
                         tags=[('field recording', 'user')])
        related_ids = {
            sync._upsert(conn, identity_key=f'field-study-{number}', source_kind='local', source_key=f'field-study-{number}',
                         item_type='video', title=f'Field recording study {number}', detail_uri='/video/example.mp4',
                         tags=[('field recording', 'user')])
            for number in range(9)
        }

    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(channel='chrome')
            page = browser.new_page(viewport={'width': width, 'height': 900})
            base = f'http://127.0.0.1:{server.server_port}'
            manage = f'{base}{MANAGE}?ui={ui}'
            assert page.goto(manage).ok
            review = os.environ.get('FLOWINONE_REVIEW_DIR')
            if review:
                page.screenshot(path=str(Path(review) / f'series-confirmation-{width}.png'))
            for name, route, episodes in (
                ('星海', '/albums/', ['第 1 卷', '第 3 卷', '第 10 卷']),
                ('Field Notes', '/watch/', ['第 1 集', '第 2 集', '第 10 集']),
            ):
                assert page.goto(manage).ok
                form = page.get_by_role('form', name=name)
                submit = form.get_by_role('button', name='確認並建立 Collection')
                if route == '/albums/':
                    submit.click()
                else:
                    submit.focus()
                    page.keyboard.press('Enter')
                page.wait_for_url('**#confirmed-series')
                saved = page.get_by_role('region', name='已確認的系列')
                saved.get_by_role('link', name=name).click()
                page.wait_for_url('**/navigator/?**')
                assert parse_qs(urlsplit(page.url).query)['sort'] == ['series_order']
                cards = page.locator('.gallery-card .gallery-card-media')
                assert cards.count() == 3
                destinations = [urlsplit(cards.nth(i).get_attribute('href')).path for i in range(3)]
                assert all(path.startswith(route) for path in destinations)
                cards.nth(1).click()
                page.wait_for_url(f'**{destinations[1]}**')
                series = page.get_by_role('region', name=name)
                assert series.locator('ol li > * > span:first-child').all_text_contents() == episodes
                playwright.expect(series.locator('[aria-current="page"]')).to_contain_text(episodes[1])
                if review:
                    series.scroll_into_view_if_needed()
                    page.screenshot(path=str(Path(review) / f'series-{route.strip("/")}-{width}.png'))
                if route == '/watch/':
                    page.evaluate('window.scrollTo(0, 0)')
                    rail = page.locator('.video-watch-sidebar')
                    steps = rail.get_by_role('navigation', name='播放清單導覽')
                    playwright.expect(steps).to_contain_text('第 2／3 部')
                    next_episode = steps.get_by_role('link', name='下一部')
                    playwright.expect(next_episode).to_be_in_viewport()
                    recommendations = page.get_by_role('region', name='接著看')
                    section = recommendations.bounding_box()
                    player = page.locator('.video-watch-stage').bounding_box()
                    assert section['y'] >= player['y'] + player['height']
                    assert section['x'] == pytest.approx(player['x'], abs=1)
                    assert section['width'] == pytest.approx(player['width'], abs=1)
                    sidebar = rail.bounding_box()
                    assert sidebar['x'] > player['x'] + player['width']
                    assert 218 <= sidebar['width'] <= 252
                    queue_card = steps.locator('a[data-playlist-video]').first
                    poster = queue_card.locator('img').bounding_box()
                    assert poster['width'] >= sidebar['width'] - 16
                    assert queue_card.locator('strong').bounding_box()['y'] >= poster['y'] + poster['height']
                    assert rail.locator('[data-playlist-video] strong').all_text_contents() == [
                        'Field Notes Episode 1', 'Field Notes Episode 2', 'Field Notes Episode 10',
                    ]
                    related = recommendations.locator('[data-related-item]')
                    playwright.expect(related).to_have_count(len(related_ids))
                    related.first.scroll_into_view_if_needed()
                    cover = related.first.locator('.detail-recommendation-cover').bounding_box()
                    title = related.first.locator('h3').bounding_box()
                    assert cover['width'] == pytest.approx((player['width'] - 36) / 4, abs=1)
                    assert cover['width'] / cover['height'] == pytest.approx(16 / 9, abs=.01)
                    assert title['y'] >= cover['y'] + cover['height']
                    assert title['x'] == pytest.approx(cover['x'], abs=1)
                    second_row = related.nth(4).locator('.detail-recommendation-cover').bounding_box()
                    assert second_row['x'] == pytest.approx(cover['x'], abs=1)
                    assert second_row['y'] > cover['y'] + cover['height']
                    related.last.scroll_into_view_if_needed()
                    playwright.expect(related.last).to_be_in_viewport()
                    assert set(related.evaluate_all('links => links.map(link => link.dataset.relatedItem)')) == related_ids
                    assert series.locator('[data-series-step="next"]').count() == 0
                    if review:
                        page.evaluate('window.scrollTo(0, 0)')
                        page.screenshot(path=str(Path(review) / f'next-episode-{width}.png'))
                        recommendations.scroll_into_view_if_needed()
                        page.screenshot(path=str(Path(review) / f'video-next-watch-{width}.png'))
                else:
                    next_episode = series.get_by_role('link', name=f'下一集 {episodes[2]}')
                    playwright.expect(page.locator('.album-related [data-reading-next]')).to_contain_text('同系列下一本')
                next_episode.click()
                page.wait_for_url(f'**{destinations[2]}**')
                assert page.locator('[data-series-step="next"]').count() == 0
                if route == '/watch/':
                    playwright.expect(steps).to_contain_text('第 3／3 部')
                    playwright.expect(steps.get_by_role('button', name='下一部')).to_be_disabled()
                    back = steps.get_by_role('link', name='上一部')
                else:
                    back = series.get_by_role('link', name=f'上一集 {episodes[1]}')
                back.focus()
                page.keyboard.press('Enter')
                page.wait_for_url(f'**{destinations[1]}**')
                if route == '/watch/':
                    href = related.first.get_attribute('href')
                    related.first.press('Enter')
                    page.wait_for_url(f'**{urlsplit(href).path}**')
                    playwright.expect(page.locator('#media-reading-title')).to_contain_text('Field recording study')
                    playwright.expect(steps).to_have_count(0)
                    page.go_back()
                    page.wait_for_url(f'**{destinations[1]}**')
                    playlists = page.get_by_role('region', name='Related Collections')
                    playlist = playlists.get_by_role('link', name='Field Notes 3 部影片')
                    playlist.scroll_into_view_if_needed()
                    playwright.expect(playlist).to_be_in_viewport()
                    assert playlists.bounding_box()['y'] >= related.last.bounding_box()['y'] + related.last.bounding_box()['height']
                    if review:
                        page.screenshot(path=str(Path(review) / f'related-playlists-{width}.png'))
                    if width == 1280:
                        playlist.click()
                    else:
                        playlist.press('Enter')
                    page.wait_for_url('**/navigator/?**')
                    assert parse_qs(urlsplit(page.url).query)['sort'] == ['series_order']
                    assert [urlsplit(link).path for link in cards.evaluate_all(
                        'links => links.map(link => link.href)'
                    )] == destinations
            browser.close()
    finally:
        server.shutdown()
        thread.join()
