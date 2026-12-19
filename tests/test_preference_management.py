"""Stored feedback management, isolated resets and real desktop form workflows."""
import json
import os
from pathlib import Path
from threading import Event, Thread
import sqlite3

from bs4 import BeautifulSoup
import pytest
from sqlalchemy import text
from werkzeug.serving import make_server

from run import create_app
from src.flowinone.catalog.browse import CatalogService
from src.flowinone.catalog.preferences import PreferenceService, PreferenceChanged, load_profile
from src.flowinone.catalog.query import CatalogQuery
from src.flowinone.catalog.sync import CatalogSyncService
from src.flowinone.resource_library.database import get_resource_database


@pytest.fixture
def feedback_library(tmp_path, monkeypatch):
    monkeypatch.setattr('src.flowinone.web.common.compute_feature_flags', lambda: {})
    app = create_app({'TESTING': True, 'FLOWINONE_RESOURCE_DB_PATH': str(tmp_path / 'feedback.db'),
                      'FLOWINONE_CATALOG_SYNC_INLINE': False, 'FLOWINONE_RESOURCE_LINK_THUMBNAILS': False})
    db = get_resource_database(Path(app.config['FLOWINONE_RESOURCE_DB_PATH']))
    ids = {}
    with db.write_transaction() as conn:
        for mode in ['music', 'nsfw', 'general']:
            for number in range(2):
                key = f'{mode}-{number}'
                ids[key] = CatalogSyncService(db)._upsert(conn, identity_key=key,
                    source_kind='bookmarks' if mode == 'music' else 'resources',
                    source_key=key, title=f'{mode} 收藏 {number} ' + ('很長的標題與線索' * 12 if number else 'Ambient sketch'),
                    item_type='web_page', original_url='https://example.test/' + key,
                    tags=(('synth' if number else 'ambient', 'manual'),),
                    metadata={'folder_path': 'Music'} if mode == 'music' else {'browse_mode': mode},
                    captured_at=f'2026-10-0{number+1}')
    CatalogService.mark_browse_data_changed(db)
    service = PreferenceService(db)
    for key, item in ids.items():
        service.set_feedback(item, key.rsplit('-', 1)[0], 'like' if key.endswith('0') else 'dislike')
    return app, db, ids


def parsed(client, mode='music', **query):
    response = client.get('/library/preferences/', query_string={'profile_mode': mode, **query})
    assert response.status_code == 200
    return BeautifulSoup(response.data, 'html.parser')


def form_data(page, action='reset', item_id=None):
    selector = f'[data-feedback-item="{item_id}"] form' if item_id else '[data-preference-reset] form'
    form = page.select_one(selector)
    return {field['name']: field.get('value', '') for field in form.select('input[name]')
            if field.get('type') != 'checkbox'}


def profile(db, mode):
    with db.engine.connect() as conn:
        return load_profile(conn, mode)


def test_history_is_separate_from_browse_mode_and_sources(feedback_library):
    app, db, ids = feedback_library
    client = app.test_client()
    client.set_cookie('flowinone_browse_mode', 'general')
    page = parsed(client, 'music', ui='workbench', source='resources')
    assert page.select_one('a.app-settings[aria-current=page]')['aria-label'] == '設定與管理'
    assert page.select_one('.mode-tabs [aria-current=page]').get_text() == '偏好管理'
    assert page.select_one('.preference-mode-tabs [aria-current=page]').get_text(' ', strip=True) == 'music 2 筆'
    assert {row['data-feedback-item'] for row in page.select('[data-feedback-item]')} == {ids['music-0'], ids['music-1']}
    assert 'ambient' in page.select_one('[data-feedback-item] .preference-feature-details').get_text() or 'synth' in page.get_text()
    assert len(page.select('.preference-mode-tabs a')) == 3
    assert all('ui=workbench' in link['href'] for link in page.select('.preference-mode-tabs a'))
    assert 'UTC+8' in page.get_text()
    assert profile(db, 'general').count == 2


@pytest.mark.parametrize('state', ['hidden', 'moved', 'removed', 'stale'])
def test_cancel_reaches_feedback_no_longer_visible_in_browse(feedback_library, state):
    app, db, ids = feedback_library
    item = ids['music-0']
    with db.write_transaction() as conn:
        if state == 'hidden':
            conn.execute(text("INSERT INTO item_user_state(catalog_item_id,hidden,updated_at) VALUES(:id,1,'2026-10-22T00:00:00Z')"), {'id': item})
        elif state == 'moved':
            conn.execute(text('UPDATE catalog_origins SET metadata_json=:metadata WHERE catalog_item_id=:id'),
                         {'id': item, 'metadata': json.dumps({'folder_path': 'hin'})})
        elif state == 'removed':
            conn.execute(text('UPDATE catalog_items SET is_deleted=1 WHERE id=:id'), {'id': item})
        else:
            conn.execute(text('UPDATE catalog_origins SET stale=1 WHERE catalog_item_id=:id'), {'id': item})
    CatalogService.mark_browse_data_changed(db)
    client = app.test_client()
    page = parsed(client)
    row = page.select_one(f'[data-feedback-item="{item}"]')
    assert row is not None
    if state == 'removed':
        assert '不再參與排序' in row.get_text() and row.select_one('th a') is None
    response = client.post('/library/preferences/?profile_mode=music', data=form_data(page, 'cancel', item))
    assert response.status_code == 303
    assert PreferenceService(db).feedback_page('music')['total'] == 1
    assert profile(db, 'nsfw').count == 2
    assert parsed(client).select_one(f'[data-feedback-item="{item}"]') is None


@pytest.mark.parametrize('mode', ['music', 'nsfw', 'general'])
def test_reset_clears_only_selected_mode_and_preserves_collection_state(feedback_library, mode):
    app, db, ids = feedback_library
    item = ids[mode + '-0']
    catalog = CatalogService(db)
    catalog.record_event(item, 'favorite')
    catalog.record_event(item, 'open')
    service = PreferenceService(db)
    other = {key: profile(db, key).revision for key in ['music', 'nsfw', 'general'] if key != mode}
    sources = ['bookmarks' if mode == 'music' else 'resources']
    old_page = catalog.list(CatalogQuery.create(mode=mode, sources=sources, sort='personalized', limit=1))
    client = app.test_client()
    page = parsed(client, mode)
    data = {**form_data(page), 'confirm_mode': mode}
    response = client.post(f'/library/preferences/?profile_mode={mode}&ui=workbench', data=data)
    assert response.status_code == 303 and 'ui=workbench' in response.location
    assert service.feedback_page(mode)['total'] == 0 and profile(db, mode).count == 0
    assert {key: profile(db, key).revision for key in other} == other
    with pytest.raises(PreferenceChanged):
        catalog.list(CatalogQuery.create(mode=mode, sources=sources, sort='personalized', limit=1, cursor=old_page['next_cursor']))
    assert [i['id'] for i in catalog.list(CatalogQuery.create(mode=mode, sources=sources, sort='personalized'))['items']] == [
        i['id'] for i in catalog.list(CatalogQuery.create(mode=mode, sources=sources, sort='recently_added'))['items']]
    with db.engine.connect() as conn:
        assert conn.execute(text('SELECT favorite,open_count FROM item_user_state WHERE catalog_item_id=:id'), {'id': item}).one() == (1, 1)
        assert conn.execute(text('SELECT COUNT(*) FROM catalog_items')).scalar() == 6
        events = conn.execute(text("SELECT metadata_json FROM catalog_events WHERE event_type='preference'")).scalars()
        assert sum(json.loads(event).get('action') == 'mode_reset' for event in events) == 2
    empty = BeautifulSoup(client.get(response.location).data, 'html.parser')
    assert empty.select_one('.preference-empty') and not empty.select('[data-preference-reset]')


@pytest.mark.parametrize('action', ['cancel', 'reset'])
def test_stale_management_form_cannot_clear_new_feedback(feedback_library, action):
    app, db, ids = feedback_library
    client = app.test_client(); page = parsed(client)
    data = form_data(page, action, ids['music-0'] if action == 'cancel' else None)
    data['confirm_mode'] = 'music'
    PreferenceService(db).set_feedback(ids['music-0'], 'music', 'dislike')
    response = client.post('/library/preferences/?profile_mode=music', data=data)
    assert response.status_code == 409
    assert '其他頁面更新' in BeautifulSoup(response.data, 'html.parser').select_one('[role=alert]').get_text()
    assert PreferenceService(db).feedback_page('music')['total'] == 2
    assert profile(db, 'music').dislikes == 2


def test_other_mode_changes_do_not_block_cancel_and_same_item_keeps_other_mode_vote(feedback_library):
    app, db, ids = feedback_library
    service = PreferenceService(db)
    with db.write_transaction() as conn:
        conn.execute(text('UPDATE catalog_origins SET metadata_json=:metadata WHERE catalog_item_id=:id'),
                     {'id': ids['music-0'], 'metadata': json.dumps({'folder_path': 'hin'})})
    CatalogService.mark_browse_data_changed(db)
    service.set_feedback(ids['music-0'], 'nsfw', 'dislike')
    client = app.test_client(); page = parsed(client)
    service.set_feedback(ids['nsfw-0'], 'nsfw', 'dislike')
    response = client.post('/library/preferences/?profile_mode=music', data=form_data(page, 'cancel', ids['music-0']))
    assert response.status_code == 303
    assert profile(db, 'nsfw').feedback[ids['music-0']] == -1
    assert ids['music-0'] not in profile(db, 'music').feedback


def test_confirmation_csrf_and_mode_validation_protect_resets(feedback_library):
    app, db, _ = feedback_library
    client = app.test_client(); page = parsed(client)
    data = form_data(page)
    assert client.post('/library/preferences/?profile_mode=music', data=data).status_code == 400
    assert client.post('/library/preferences/?profile_mode=music', data={**data, 'confirm_mode': 'nsfw'}).status_code == 400
    valid = {**data, 'confirm_mode': 'music'}
    assert client.post('/library/preferences/?profile_mode=nsfw', data=valid).status_code == 400
    assert client.post('/library/preferences/?profile_mode=music', data={**valid, 'csrf_token': ''}).status_code == 403
    assert client.post('/library/preferences/?profile_mode=music', data=valid, headers={'Origin': 'https://example.test'}).status_code == 403
    for query in ['profile_mode=all', 'profile_mode=music&profile_mode=nsfw', 'profile_mode=music&page=bad', 'page=0']:
        assert client.get('/library/preferences/?' + query).status_code == 400
    assert profile(db, 'music').count == 2


def test_bounded_pagination_can_cancel_final_row_and_clamp_page(feedback_library):
    app, db, ids = feedback_library
    with db.write_transaction() as conn:
        for number in range(49):
            item = CatalogSyncService(db)._upsert(conn, identity_key=f'extra-{number}', source_kind='bookmarks',
                source_key=f'extra-{number}', title=f'Extra {number}', item_type='web_page', metadata={'folder_path': 'Music'})
            conn.execute(text('INSERT INTO catalog_preference_feedback VALUES(:mode,:id,1,:features,:date)'),
                         {'mode': 'music', 'id': item, 'features': '{"tags":[],"words":[]}', 'date': '2026-10-22T00:00:00Z'})
    client = app.test_client(); first = parsed(client)
    assert len(first.select('[data-feedback-item]')) == 50
    last = parsed(client, page=999)
    assert len(last.select('[data-feedback-item]')) == 1 and '第 2／2 頁' in last.get_text()
    item = last.select_one('[data-feedback-item]')['data-feedback-item']
    response = client.post('/library/preferences/?profile_mode=music&page=2', data=form_data(last, 'cancel', item))
    assert response.status_code == 303
    updated = BeautifulSoup(client.get(response.location).data, 'html.parser')
    assert len(updated.select('[data-feedback-item]')) == 50 and '下一頁' not in updated.get_text()
    assert client.get('/library/preferences/').status_code == 200


def test_reset_serializes_version_check_with_an_independent_writer(feedback_library, monkeypatch):
    _, db, ids = feedback_library
    service = PreferenceService(db)
    revision = service.feedback_page('music')['revision']
    started, finished, errors = Event(), Event(), []

    def write_new_vote():
        try:
            with sqlite3.connect(db.path, timeout=5) as conn:
                started.set()
                conn.execute('''INSERT OR REPLACE INTO catalog_preference_feedback
                    VALUES('music',?,1,'{"tags":["new"],"words":[]}','2026-10-23T00:00:00Z')''', (ids['music-0'],))
        except Exception as exc:
            errors.append(exc)
        finally:
            finished.set()

    writer = Thread(target=write_new_vote)
    original = service._feedback_rows
    def after_version_read(conn, mode):
        rows = original(conn, mode)
        writer.start()
        assert started.wait(2)
        assert not finished.wait(.1), 'Another writer entered between version check and deletion'
        return rows
    monkeypatch.setattr(service, '_feedback_rows', after_version_read)
    assert service.remove_feedback('music', revision) == 2
    writer.join(timeout=5)
    assert finished.is_set() and not errors
    assert PreferenceService(db).feedback_page('music')['total'] == 1
    assert profile(db, 'music').feedback[ids['music-0']] == 1
    assert profile(db, 'nsfw').count == 2


@pytest.mark.parametrize('ui,width', [('baseline', 1280), ('baseline', 1440), ('workbench', 1280), ('workbench', 1440)])
def test_desktop_management_cancel_and_reset_each_mode(feedback_library, tmp_path, ui, width):
    playwright = pytest.importorskip('playwright.sync_api')
    app, db, ids = feedback_library
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True); thread.start()
    captures = Path(os.environ.get('FLOWINONE_REVIEW_DIR', tmp_path)); captures.mkdir(parents=True, exist_ok=True)
    errors = []
    try:
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(channel='chrome', headless=True)
            page = browser.new_page(viewport={'width': width, 'height': 900})
            page.on('pageerror', lambda error: errors.append(str(error)))
            def capture(name):
                page.evaluate('window.scrollTo({top:0,behavior:"instant"})')
                page.screenshot(path=str(captures / f'{name}-{ui}-{width}.png'), full_page=True)
            page.goto(f'http://127.0.0.1:{server.server_port}/library/preferences/?profile_mode=music&ui={ui}', wait_until='networkidle')
            page.locator('.preference-feature-details summary').first.click()
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            capture('history')
            for mode in ['music', 'nsfw', 'general']:
                if mode != 'music':
                    with page.expect_navigation(wait_until='networkidle'):
                        page.locator(f'.preference-mode-tabs a[href*="profile_mode={mode}"]').click()
                assert page.locator('html').get_attribute('data-ui') == ui
                row = page.locator(f'[data-feedback-item="{ids[mode+"-0"]}"]')
                cancel = row.get_by_role('button', name='取消', exact=False)
                if mode == 'music':
                    pending = []
                    def hold(route):
                        if route.request.method == 'POST': pending.append((route, route.fetch(max_redirects=0)))
                        else: route.continue_()
                    page.route('**/library/preferences/**', hold)
                    cancel.focus(); page.keyboard.press('Enter')
                    page.wait_for_timeout(200)
                    page.keyboard.press('Enter'); page.wait_for_timeout(150)
                    assert len(pending) == 1
                    assert 'action=cancel' in pending[0][0].request.post_data
                    with page.expect_navigation(wait_until='networkidle'):
                        pending[0][0].fulfill(response=pending[0][1])
                    page.unroute('**/library/preferences/**', hold)
                else:
                    with page.expect_navigation(wait_until='networkidle'): cancel.click()
                playwright.expect(row).to_have_count(0)
                playwright.expect(page.locator('[role=status]').filter(has_text='已取消')).to_be_visible()
                page.locator('[data-preference-reset] > summary').click()
                reset = page.locator('[data-preference-reset] button')
                reset.click()
                assert page.locator('[data-preference-reset] input[type=checkbox]').evaluate('(node)=>node.validity.valueMissing')
                assert PreferenceService(db).feedback_page(mode)['total'] == 1
                page.locator('[data-preference-reset] input[type=checkbox]').check()
                if mode == 'music': capture('reset')
                with page.expect_navigation(wait_until='networkidle'): reset.click()
                playwright.expect(page.locator('.preference-empty')).to_be_visible()
                assert PreferenceService(db).feedback_page(mode)['total'] == 0
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            capture('empty')
            with page.expect_navigation(wait_until='networkidle'):
                page.get_by_role('button', name='瀏覽 General 並累積回饋', exact=True).click()
            assert '/navigator/' in page.url and 'sort=personalized' in page.url
            playwright.expect(page.locator('body')).to_have_attribute('data-browse-mode', 'general')
            assert errors == []
            browser.close()
    finally:
        server.shutdown(); thread.join(timeout=5)
