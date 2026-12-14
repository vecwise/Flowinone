"""Career quick preview ranking, feedback, and desktop controls."""

import os
from pathlib import Path
from threading import Thread
from urllib.parse import urlencode

import pytest
from sqlalchemy import text
from werkzeug.serving import make_server

from run import create_app
from src.flowinone.catalog.bookmark_archive import BookmarkArchiveService
from src.flowinone.catalog.browse import CatalogService
from src.flowinone.catalog.sync import CatalogSyncService
from src.flowinone.resource_library.database import get_resource_database
from src.flowinone.web.browse_modes import COOKIE_NAME as MODE_COOKIE
from src.flowinone.web.browse_sources import COOKIE_NAME as SOURCES_COOKIE


@pytest.fixture
def career_recommendations(tmp_path, monkeypatch):
    monkeypatch.setattr('src.flowinone.web.common.compute_feature_flags',
                        lambda: {'eagle': False, 'chrome': False, 'youtube': False, 'db': False})
    app = create_app({'TESTING': True, 'FLOWINONE_CATALOG_SYNC_INLINE': False,
                      'FLOWINONE_RESOURCE_DB_PATH': str(tmp_path / 'recommendations.db'),
                      'FLOWINONE_RESOURCE_LINK_THUMBNAILS': False})
    db = get_resource_database(tmp_path / 'recommendations.db', migrate=True)
    sync = CatalogSyncService(db)
    records = [
        ('anchor', 'resources', '履歷量化成果指南', ['STAR'], 'Use metrics for impact'),
        ('anchor', 'bookmarks', '履歷量化成果指南', ['STAR'], ''),
        ('query', 'resources', '面試案例 [原文]', [], 'Which metrics make the difference?'),
        ('query', 'bookmarks', '面試案例 [原文]', [], ''),
        ('tag', 'bookmarks', '求職 STAR 架構', ['STAR'], ''),
        ('title', 'resources', '履歷量化成果案例', [], ''),
        ('extra', 'resources', '履歷量化成果寫作實戰技巧', [], ''),
        ('generic', 'resources', '履歷範本', [], ''),
        ('outside', 'resources', '量化成果研究報告', ['STAR'], 'metrics'),
        ('local', 'local', '履歷量化成果', ['STAR'], 'metrics'),
        ('hidden', 'resources', '履歷量化成果', ['STAR'], 'metrics'),
        ('deleted', 'resources', '履歷量化成果', ['STAR'], 'metrics'),
        ('stale', 'bookmarks', '履歷量化成果', ['STAR'], 'metrics'),
        ('archived', 'bookmarks', '履歷量化成果', ['STAR'], 'metrics'),
    ]
    ids = {}
    with db.write_transaction() as conn:
        for key, source, title, tags, extracted in records:
            original = f'https://example.test/{key}'
            detail = f'/resources/{key}/' if source == 'resources' else original
            ids[key] = sync._upsert(conn, identity_key=key, source_kind=source, source_key=key,
                                   item_type='web_page', title=title, extracted_text=extracted,
                                   tags=[(tag, 'user') for tag in tags], original_url=original,
                                   detail_uri=detail, captured_at='2026-10-21')
        conn.execute(text('UPDATE catalog_items SET is_deleted=1 WHERE id=:id'), {'id': ids['deleted']})
        conn.execute(text('UPDATE catalog_origins SET stale=1 WHERE catalog_item_id=:id'), {'id': ids['stale']})
    CatalogService(db).record_event(ids['hidden'], 'hide')
    BookmarkArchiveService(db).set_archived(ids['archived'], True)
    return app, db, ids


def related(client, anchor, **filters):
    response = client.get(f'/api/catalog/items/{anchor}/related', query_string={
        'target': 'collection:career', 'surface': 'career-preview', 'media': 'page', 'q': 'metrics', **filters,
    })
    assert response.status_code == 200, response.json
    return response.json['items']


def test_career_context_ranking_reasons_and_scope(career_recommendations):
    app, db, ids = career_recommendations
    client = app.test_client()
    anchor = ids['anchor']
    cards = related(client, anchor)
    assert [card['id'] for card in cards] == [ids[key] for key in ('query', 'tag', 'title')]
    assert [card['recommendation_reason'] for card in cards] == [
        '符合搜尋「metrics」', '共同標籤：STAR', '標題相近',
    ]
    assert cards[0]['original_uri'] == 'https://example.test/query'
    assert related(client, anchor, q='量化成果')[0]['id'] == ids['title']
    assert [card['id'] for card in related(client, anchor, q='', limit=1)] == [ids['tag']]
    assert [card['id'] for card in related(client, anchor, tags='STAR')] == [ids['tag']]
    assert {card['id'] for card in related(client, anchor, scope='resources')} == {
        ids[key] for key in ('query', 'title', 'extra')}
    assert related(client, anchor, source='local') == []
    assert related(client, ids['generic'], q='') == []
    assert related(client, ids['outside']) == []
    regular = client.get(f'/api/catalog/items/{anchor}/related',
                         query_string={'target': 'collection:career', 'q': 'metrics'})
    assert regular.status_code == 200
    assert all('career_feedback_token' not in card for card in regular.json['items'])

    CatalogService(db).record_event(anchor, 'view')
    CatalogService(db).record_event(ids['query'], 'view')
    assert [card['id'] for card in related(client, anchor, unviewed=True)] == [
        ids[key] for key in ('tag', 'title', 'extra')]
    client.set_cookie(SOURCES_COOKIE, 'bookmarks')
    assert [card['id'] for card in related(client, anchor, source='resources')] == [ids['query'], ids['tag']]


def test_career_feedback_is_editable_and_scoped_to_search(career_recommendations):
    app, db, ids = career_recommendations
    client = app.test_client()
    anchor = ids['anchor']
    cards = related(client, anchor)
    card = next(card for card in cards if card['id'] == ids['tag'])
    assert card['career_feedback'] is None
    endpoint = '/api/catalog/career-recommendation-feedback'
    payload = {'token': card['career_feedback_token'], 'feedback': 'helpful'}
    assert client.post(endpoint, json={**payload, 'token': 'bad-token'}).status_code == 400
    client.set_cookie(MODE_COOKIE, 'h')
    assert client.post(endpoint, json=payload).status_code == 409
    client.delete_cookie(MODE_COOKIE)
    assert client.post(endpoint, json=payload).status_code == 204
    assert client.post(endpoint, json={**payload, 'feedback': 'irrelevant'}).status_code == 204
    assert related(client, anchor)[1]['career_feedback'] == 'irrelevant'
    assert related(client, anchor, q='')[0]['career_feedback'] is None
    with db.engine.connect() as conn:
        assert conn.execute(text('SELECT count(*) FROM catalog_career_recommendation_feedback')).scalar() == 1


@pytest.mark.parametrize(('width', 'ui'), [(1280, 'baseline'), (1440, 'workbench')])
def test_career_preview_desktop(career_recommendations, width, ui):
    playwright = pytest.importorskip('playwright.sync_api')
    app, _db, ids = career_recommendations
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f'http://127.0.0.1:{server.server_port}'
    try:
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(channel='chrome', headless=True)
            page = browser.new_page(viewport={'width': width, 'height': 900},
                                    permissions=['clipboard-read', 'clipboard-write'])
            page.route('https://**/*', lambda route: route.abort())
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            params = urlencode({'target': 'collection:career', 'q': 'metrics', 'media': 'page', 'ui': ui})
            page.goto(f'{base}/navigator/?{params}')
            anchor = page.locator(f'[data-navigator-item="{ids["anchor"]}"] [data-gallery-detail-open]').first
            anchor.press('Enter')
            rail = page.locator('[data-gallery-detail-related]')
            cards = rail.locator('[data-career-recommendation]')
            playwright.expect(cards).to_have_count(3)
            first = cards.first
            playwright.expect(first).to_contain_text('符合搜尋「metrics」')
            assert rail.evaluate('(node) => node.scrollWidth <= node.clientWidth')
            copy = first.get_by_role('button', name='複製 Markdown 連結')
            copy.click()
            playwright.expect(first.get_by_role('status')).to_have_text('已複製 Markdown 連結。')
            markdown = r'[面試案例 \[原文\]](<https://example.test/query>)'
            assert page.evaluate('navigator.clipboard.readText()') == markdown

            helpful = first.get_by_role('button', name='有幫助')
            helpful.press('Enter')
            playwright.expect(helpful).to_have_attribute('aria-pressed', 'true')
            irrelevant = first.get_by_role('button', name='不相關')
            irrelevant.click()
            playwright.expect(irrelevant).to_have_attribute('aria-pressed', 'true')
            playwright.expect(helpful).to_have_attribute('aria-pressed', 'false')
            if output := os.environ.get('FLOWINONE_REVIEW_DIR'):
                review_dir = Path(output)
                review_dir.mkdir(parents=True, exist_ok=True)
                page.screenshot(path=review_dir / f'career-preview-{width}.png')

            page.keyboard.press('Escape')
            playwright.expect(anchor).to_be_focused()
            page.reload()
            anchor.press('Enter')
            playwright.expect(irrelevant).to_have_attribute('aria-pressed', 'true')
            page.evaluate("() => { navigator.clipboard.writeText = () => Promise.reject(new Error('Denied')); }")
            copy.press('Enter')
            fallback = first.get_by_role('textbox', name='Markdown 連結')
            playwright.expect(fallback).to_be_focused()
            assert fallback.evaluate('(input) => input.value.slice(input.selectionStart, input.selectionEnd)') == markdown
            assert not errors
            browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=3)
