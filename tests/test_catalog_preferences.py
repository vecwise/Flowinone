"""Mode-isolated, explicit feedback ranking with stable paging and honest reasons."""
import json
import os
from pathlib import Path
from threading import Thread
from werkzeug.serving import make_server

from bs4 import BeautifulSoup
import pytest
from sqlalchemy import text

from run import create_app
from src.flowinone.catalog.browse import CatalogService
from src.flowinone.catalog.preferences import PreferenceService, PreferenceChanged, features, load_profile
from src.flowinone.catalog.query import CatalogQuery
from src.flowinone.catalog.sync import CatalogSyncService
from src.flowinone.resource_library.database import get_resource_database


@pytest.fixture
def library(tmp_path, monkeypatch):
    monkeypatch.setattr(CatalogService, '_eagle_allowed', lambda self: True)
    monkeypatch.setattr('src.flowinone.catalog.blueprint.is_eagle_available', lambda: True)
    monkeypatch.setattr('src.flowinone.web.common.compute_feature_flags', lambda: {})
    path = tmp_path / 'preferences.sqlite3'
    app = create_app({'TESTING': True, 'FLOWINONE_RESOURCE_DB_PATH': str(path),
        'FLOWINONE_CATALOG_SYNC_INLINE': False, 'FLOWINONE_RESOURCE_LINK_THUMBNAILS': False})
    db = get_resource_database(path)
    ids = {}
    with db.write_transaction() as conn:
        for mode in ('general', 'nsfw', 'music'):
            for name, title, tag, date in [('seed', 'Ambient arrangement', 'synth', '01'),
                ('match', 'Quiet arrangement', 'synth', '02'), ('opposite', 'Rhythmic composition', 'drums', '03'),
                ('neutral', 'Landscape study', 'photo', '04'), ('untagged', 'Ambient practice', '', '05')]:
                key = f'{mode}-{name}'
                ids[key] = CatalogSyncService(db)._upsert(conn, identity_key=key,
                    source_kind='bookmarks' if mode == 'music' else 'resources',
                    source_key=key, title=title, item_type='web_page', original_url='https://example.test/' + key,
                    detail_uri='https://example.test/' + key, tags=((tag, 'manual'),) if tag else (),
                    thumbnail_ref='/static/default_thumbnail.svg',
                    metadata={'folder_path': 'Music'} if mode == 'music' else {'browse_mode': mode},
                    captured_at='2026-10-' + date)
    CatalogService.mark_browse_data_changed(db)
    return app, db, ids


def profile(db, mode):
    with db.engine.connect() as conn:
        return load_profile(conn, mode)


def ranked(db, mode, **kwargs):
    return CatalogService(db).list(CatalogQuery.create(mode=mode, sources=['bookmarks' if mode == 'music' else 'resources'],
                                                       sort='personalized', **kwargs))


def test_modes_learn_independently_and_explicit_negative_remains_visible(library):
    _, db, ids = library
    service = PreferenceService(db)
    service.set_feedback(ids['general-seed'], 'general', 'like')
    service.set_feedback(ids['music-seed'], 'music', 'dislike')
    general = ranked(db, 'general')
    positions = {item['id']: n for n, item in enumerate(general['items'])}
    assert positions[ids['general-match']] < positions[ids['general-neutral']]
    match = next(item for item in general['items'] if item['id'] == ids['general-match'])
    assert match['preference']['reason'] == '符合偏好標籤：synth'
    music = ranked(db, 'music')
    positions = {item['id']: n for n, item in enumerate(music['items'])}
    assert positions[ids['music-neutral']] < positions[ids['music-match']]
    assert music['items'][-1]['id'] == ids['music-seed']
    assert music['total_estimate'] == 5
    assert ranked(db, 'nsfw')['preference_profile']['count'] == 0
    assert {item['id'] for item in music['items']} == {value for key, value in ids.items() if key.startswith('music-')}


def test_cold_start_clear_and_idempotence_do_not_use_opens_or_favorites(library):
    _, db, ids = library
    catalog, service = CatalogService(db), PreferenceService(db)
    catalog.record_event(ids['general-seed'], 'open')
    catalog.record_event(ids['general-seed'], 'favorite')
    baseline = catalog.list(CatalogQuery.create(mode='general', sources=['resources']))
    assert [i['id'] for i in ranked(db, 'general')['items']] == [i['id'] for i in baseline['items']]
    first = service.set_feedback(ids['general-seed'], 'general', 'like')
    again = service.set_feedback(ids['general-seed'], 'general', 'like')
    assert first == again and first['profile']['count'] == 1
    service.set_feedback(ids['general-seed'], 'general', 'dislike')
    assert profile(db, 'general').count == 1 and profile(db, 'general').dislikes == 1
    service.set_feedback(ids['general-seed'], 'general', 'none')
    assert profile(db, 'general').count == 0
    assert [i['id'] for i in ranked(db, 'general')['items']] == [i['id'] for i in baseline['items']]
    with db.engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM catalog_events WHERE event_type='preference'")).scalar() == 3
        state = conn.execute(text('SELECT favorite,open_count FROM item_user_state WHERE catalog_item_id=:id'), {'id': ids['general-seed']}).one()
        assert state == (1, 1)


def test_title_terms_help_untagged_items_and_mode_names_are_not_taste(library):
    _, db, ids = library
    PreferenceService(db).set_feedback(ids['general-seed'], 'general', 'like')
    result = ranked(db, 'general')
    untagged = next(item for item in result['items'] if item['id'] == ids['general-untagged'])
    assert untagged['preference']['reason'] == '符合偏好標題線索：ambient'
    assert features('履歷設計 CV', ['NSFW', 'music', 'General', ' Visual Art ']) == {
        'tags': ['visual art'], 'words': ['cv', '履歷', '歷設', '設計']}


@pytest.mark.parametrize('reverse', [False, True])
def test_cursor_pages_are_stable_with_score_and_recent_ties(library, reverse):
    _, db, ids = library
    PreferenceService(db).set_feedback(ids['general-seed'], 'general', 'like')
    expected = [item['id'] for item in ranked(db, 'general')['items']]
    if reverse:
        expected.reverse()
    query = CatalogQuery.create(mode='general', sources=['resources'], sort='personalized', reverse=reverse, limit=1)
    seen = []
    while True:
        result = CatalogService(db).list(query)
        seen.extend(item['id'] for item in result['items'])
        if not result['next_cursor']:
            break
        query = CatalogQuery.create(**{**query.public_dict(), 'cursor': result['next_cursor']})
        assert len(seen) < 5
    assert seen == expected and len(set(seen)) == 5


def test_only_same_mode_feedback_invalidates_old_cursors(library):
    _, db, ids = library
    page = ranked(db, 'general', limit=1)
    query = CatalogQuery.create(mode='general', sources=['resources'], sort='personalized', limit=1, cursor=page['next_cursor'])
    PreferenceService(db).set_feedback(ids['music-seed'], 'music', 'like')
    assert CatalogService(db).list(query)['items']
    PreferenceService(db).set_feedback(ids['general-seed'], 'general', 'like')
    with pytest.raises(PreferenceChanged):
        CatalogService(db).list(query)


def test_feedback_snapshot_stays_in_original_mode_after_reclassification(library):
    _, db, ids = library
    service = PreferenceService(db)
    service.set_feedback(ids['general-seed'], 'general', 'like')
    revision = profile(db, 'general').revision
    with db.write_transaction() as conn:
        conn.execute(text("UPDATE catalog_origins SET source_kind='bookmarks', metadata_json=:metadata WHERE catalog_item_id=:id"),
                     {'metadata': json.dumps({'folder_path': 'Music'}), 'id': ids['general-seed']})
    CatalogService.mark_browse_data_changed(db)
    assert profile(db, 'general').revision == revision
    assert profile(db, 'music').count == 0
    service.set_feedback(ids['general-seed'], 'music', 'dislike')
    assert profile(db, 'general').likes == 1 and profile(db, 'music').dislikes == 1
    # Music membership overlaps General. Moving under hin then removes access to both.
    with db.write_transaction() as conn:
        conn.execute(text("UPDATE catalog_origins SET metadata_json=:data WHERE catalog_item_id=:id"),
                     {'data': json.dumps({'folder_path': 'hin / Music'}), 'id': ids['general-seed']})
    for mode in ('general','music'):
        with pytest.raises(LookupError):
            service.set_feedback(ids['general-seed'], mode, 'none')


def test_scope_search_and_favorites_still_filter_before_ranking(library):
    _, db, ids = library
    PreferenceService(db).set_feedback(ids['general-seed'], 'general', 'like')
    CatalogService(db).record_event(ids['general-neutral'], 'favorite')
    result = ranked(db, 'general', favorite=True)
    assert [item['id'] for item in result['items']] == [ids['general-neutral']]
    result = ranked(db, 'general', q='quiet')
    assert [item['id'] for item in result['items']] == [ids['general-match']]
    assert CatalogService(db).list(CatalogQuery.create(mode='general', sources=['local'], sort='personalized'))['items'] == []


def test_api_rejects_cross_mode_stale_tabs_hidden_and_unselected_sources(library):
    app, db, ids = library
    client = app.test_client()
    url = f"/api/catalog/items/{ids['general-seed']}/preference?source=resources&mode=general"
    response = client.post(url, json={'mode': 'general', 'value': 'like'})
    assert response.status_code == 200 and response.json['profile']['likes'] == 1
    assert client.post(url.replace('mode=general', 'mode=music'),
                       json={'mode': 'general', 'value': 'dislike'}).status_code == 409
    wrong_item = f"/api/catalog/items/{ids['general-seed']}/preference?source=resources&mode=music"
    assert client.post(wrong_item, json={'mode': 'music', 'value': 'like'}).status_code == 404
    assert client.post(url.replace('source=resources', 'source=local'),
                       json={'mode': 'general', 'value': 'like'}).status_code == 404
    CatalogService(db).record_event(ids['general-seed'], 'hide')
    assert client.post(url, json={'mode': 'general', 'value': 'none'}).status_code == 404
    assert client.post(url, json={'mode': 'general', 'value': 'guess'}).status_code == 400
    assert client.post(url, json={'mode': 'all', 'value': 'like'}).status_code == 400


def test_html_controls_persist_and_stale_cursor_restarts_without_losing_filters(library):
    app, db, ids = library
    client = app.test_client()
    url = '/navigator/?mode=general&source=resources&sort=personalized&limit=1&reverse=1&q=arrangement'
    page = BeautifulSoup(client.get(url).data, 'html.parser')
    assert page.select_one('[data-catalog-sort] option[selected]')['value'] == 'personalized'
    assert '尚無回饋' in page.select_one('[data-preference-summary]').get_text()
    next_url = page.select_one('[data-browse-next]')['href']
    PreferenceService(db).set_feedback(ids['general-seed'], 'general', 'like')
    api_cursor = ranked(db, 'general', limit=1)['next_cursor']
    PreferenceService(db).set_feedback(ids['general-match'], 'general', 'like')
    assert client.get('/api/catalog/items', query_string={'mode': 'general', 'source': 'resources', 'sort': 'personalized', 'limit': 1, 'cursor': api_cursor}).status_code == 409
    restarted = client.get(next_url)
    assert restarted.status_code == 302 and 'cursor=' not in restarted.location
    assert 'reverse=1' in restarted.location and 'q=arrangement' in restarted.location
    page = BeautifulSoup(client.get('/navigator/?mode=general&source=resources&sort=personalized').data, 'html.parser')
    seed = page.select_one('#item-' + ids['general-seed'])
    assert seed.select_one('[data-preference-value=like]')['aria-pressed'] == 'true'
    ordinary = BeautifulSoup(client.get('/navigator/?mode=general&source=resources&sort=title').data, 'html.parser')
    assert ordinary.select_one('#item-' + ids['general-seed'] + ' .gallery-card-more [data-preference-value=like]')['aria-pressed'] == 'true'


@pytest.mark.parametrize('width', [1280, 1440])
def test_desktop_feedback_keyboard_and_independent_modes(library, tmp_path, width):
    playwright = pytest.importorskip('playwright.sync_api')
    app, db, ids = library
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    captures = Path(os.environ.get('FLOWINONE_REVIEW_DIR', tmp_path))
    captures.mkdir(parents=True, exist_ok=True)
    errors = []
    try:
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(channel='chrome', headless=True)
            page = browser.new_page(viewport={'width': width, 'height': 900})
            page.on('pageerror', lambda error: errors.append(str(error)))
            base = f'http://127.0.0.1:{server.server_port}'

            def open_listing(mode):
                source = 'bookmarks' if mode == 'music' else 'resources'
                page.goto(f'{base}/navigator/?mode={mode}&source={source}&sort=personalized',
                          wait_until='networkidle')
                playwright.expect(page.locator('body')).to_have_attribute('data-browse-mode', mode)

            open_listing('general')
            seed = page.locator('#item-' + ids['general-seed'])
            like = seed.get_by_role('button', name='喜歡這類：Ambient arrangement', exact=True)
            initial_url = page.url
            like.click()
            playwright.expect(like).to_have_attribute('aria-pressed', 'true')
            assert page.url == initial_url
            playwright.expect(page.locator('[data-preference-summary]')).to_contain_text('1 筆')
            with page.expect_navigation(wait_until='networkidle'):
                page.locator('[data-preference-reapply]').click()
            assert page.locator('[data-navigator-item]').first.get_attribute('data-navigator-item') == ids['general-seed']
            playwright.expect(seed.locator('.preference-reason')).to_contain_text('喜歡這類')
            page.screenshot(path=str(captures / f'preferences-general-{width}.png'), full_page=True)
            like.focus()
            page.keyboard.press('Space')
            playwright.expect(like).to_have_attribute('aria-pressed', 'false')
            playwright.expect(page.locator('[data-preference-summary]')).to_contain_text('尚無回饋')
            like.click()
            playwright.expect(like).to_have_attribute('aria-pressed', 'true')
            for mode in ('music', 'nsfw'):
                page.goto(base + f'/home/{mode}/', wait_until='domcontentloaded')
                open_listing(mode)
                playwright.expect(page.locator('[data-preference-summary]')).to_contain_text('尚無回饋')
                current = page.locator('#item-' + ids[mode + '-seed'])
                current.get_by_role('button', name='少看這類：Ambient arrangement', exact=True).click()
                playwright.expect(current.locator('[data-preference-value=dislike]')).to_have_attribute('aria-pressed', 'true')
                with page.expect_navigation(wait_until='networkidle'):
                    page.locator('[data-preference-reapply]').click()
                assert page.locator('[data-navigator-item]').last.get_attribute('data-navigator-item') == ids[mode + '-seed']
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                page.screenshot(path=str(captures / f'preferences-{mode}-{width}.png'), full_page=True)
            page.goto(base + '/home/general/', wait_until='domcontentloaded')
            open_listing('general')
            playwright.expect(page.locator('#item-' + ids['general-seed'] + ' [data-preference-value=like]')).to_have_attribute('aria-pressed', 'true')
            assert errors == []
            browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=5)
