"""Offline series grouping and its management preview."""

import json
import os
from pathlib import Path
from threading import Thread
from urllib.parse import parse_qs, urlencode, urlsplit

from bs4 import BeautifulSoup
import pytest
from sqlalchemy import text
from werkzeug.serving import make_server

from run import create_app
from src.flowinone.catalog.classification import ClassificationService
from src.flowinone.catalog.series_preview import _numbered_name, preview_series
from src.flowinone.catalog.sync import CatalogSyncService
from src.flowinone.resource_library.database import get_resource_database


@pytest.fixture
def library(tmp_path, monkeypatch, automatic_local):
    path = tmp_path / 'series.db'
    app = create_app({'TESTING': True, 'FLOWINONE_RESOURCE_DB_PATH': str(path),
                      'FLOWINONE_CATALOG_SYNC_INLINE': False, 'FLOWINONE_RESOURCE_LINK_THUMBNAILS': False})
    db = get_resource_database(path)
    sync = CatalogSyncService(db)

    def no_network(*args, **kwargs):
        pytest.fail('The preview must read the saved Catalog without probing Eagle.')

    monkeypatch.setattr('src.flowinone.web.common.is_eagle_available', no_network)
    monkeypatch.setattr('src.flowinone.catalog.eagle_library.get_eagle_catalog_source', no_network)
    monkeypatch.setattr('src.flowinone.catalog.folders.get_eagle_catalog_folders', no_network)
    monkeypatch.setattr('src.flowinone.catalog.blueprint.is_eagle_available', no_network)

    def add(key, title, *, kind='video', source='local', folder='', captured_at='', metadata=None, url=''):
        if folder and source == 'local':
            source_path = f'{folder}/{key}.mp4'
        else:
            source_path = ''
        with db.write_transaction() as conn:
            return sync._upsert(conn, identity_key=key, source_kind=source, source_key=key, item_type=kind,
                                title=title, captured_at=captured_at, source_path=source_path,
                                detail_uri=f'/video/{key}/?src=internal' if source == 'local' else '',
                                original_url=url, metadata=metadata)

    return app, db, add


@pytest.mark.parametrize(('title', 'name', 'episode'), [
    ('《星海》第１卷', '星海', '第 1 卷'),
    ('星海 第十二話', '星海', '第 12 話'),
    ('星海 VOL. 3.cbz', '星海', '第 3 卷'),
    ('星海 S02E03 - The Crossing.mp4', '星海', 'S02E03'),
    ('星海 Season 2 Episode 03', '星海', 'S02E03'),
    ('星海 Episode 010', '星海', '第 10 集'),
    ('星海第3卷 - 一段故事', '星海', '第 3 卷'),
    ('第两百章', None, None),
    ('星海 Vol. 1-3', None, None),
    ('星海 Ep 1 – Ep 3', None, None),
    ('星海 S01E01-E03', None, None),
    ('星海 Episode 1.5', None, None),
    ('星海 2026 1080p', None, None),
])
def test_numbering_formats_and_ambiguous_numbers(title, name, episode):
    result = _numbered_name(title)
    assert ((result[0], result[1].label) if result else (None, None)) == (name, episode)


def test_title_candidates_sort_by_episode_keep_duplicates_and_use_time_only_as_support(library):
    _app, db, add = library
    first = add('first', 'Field Notes Episode 02', captured_at='2026-10-01', folder='Projects/Field Notes')
    third = add('third', 'FIELD NOTES Ep. 3', captured_at='2026-10-03', folder='Projects/Field Notes')
    duplicate = add('duplicate', 'Field Notes Ep. 3 1080p', captured_at='2026-10-04', folder='Projects/Field Notes')
    last = add('last', 'Field Notes Episode 10', captured_at='2026-10-05', folder='Projects/Field Notes')
    add('noise-a', 'Field Notes Extras Episode 1', captured_at='2026-10-02', folder='Projects/Field Notes')
    add('noise-b', 'Field Note Episode 1', captured_at='2026-10-02', folder='Projects/Field Notes')
    add('noise-c', 'Field Notes bonus 2026', captured_at='2026-10-02', folder='Projects/Field Notes')
    add('scope', 'Field Notes Episode 1', kind='image', captured_at='2026-10-02')
    add('only-one', 'Only One Episode 1', captured_at='2026-10-01')
    add('same-number', 'Only One Episode 1 copy', captured_at='2026-10-01')

    group, = preview_series(db)
    assert group['name'] == 'Field Notes'
    assert group['episode_count'] == 3
    entries = group['entries']
    assert [entry['episode'] for entry in entries] == ['第 2 集', '第 3 集', '第 3 集', '第 10 集']
    assert entries[0]['id'] == first and entries[-1]['id'] == last
    assert {entry['id'] for entry in entries[1:3]} == {third, duplicate}
    assert '同一個以系列命名的資料夾' in group['reasons']
    assert '收錄時間相距 7 天內（輔助）' in group['reasons']
    assert '有同集數的多筆收藏，版本待核對' in group['reasons']
    with db.write_transaction() as conn:
        conn.execute(text("UPDATE catalog_items SET captured_at='2021-12-31' WHERE id=:id"), {'id': last})
    updated, = preview_series(db)
    assert updated['entries'] == entries
    assert all('收錄時間' not in reason for reason in updated['reasons'])


def test_manual_series_fields_author_conflicts_and_catalog_visibility(library):
    _app, db, add = library
    fields = ClassificationService(db)
    fields.save_field('series', '系列', 'text', [])
    fields.save_field('author', '作者', 'text', [])
    first = add('one', 'Opening S01E02', source='bookmarks', kind='bookmark', url='https://www.youtube.com/watch?v=abcdef1')
    second = add('two', 'Return S02E01')
    unrelated = add('three', 'Extras S02E03')
    fields.update(first, {'series': ['夜航'], 'author': ['Sam']})
    fields.update(second, {'series': ['夜航'], 'author': ['Sam']})
    fields.update(unrelated, {'series': ['夜航'], 'author': ['Jo']})
    hidden = add('hidden', '夜航 S01E03')
    stale = add('stale', '夜航 S01E04')
    manual_empty = add('empty', '夜航 S01E05')
    fields.update(manual_empty, {'series': []})
    with db.write_transaction() as conn:
        conn.execute(text("INSERT INTO item_user_state(catalog_item_id,hidden,updated_at) VALUES (:id,1,'2026-10-01')"),
                     {'id': hidden})
        conn.execute(text('UPDATE catalog_origins SET stale=1 WHERE catalog_item_id=:id'), {'id': stale})

    group, = preview_series(db)
    assert group['name'] == '夜航'
    assert [entry['id'] for entry in group['entries']] == [first, second]
    assert [entry['episode'] for entry in group['entries']] == ['S01E02', 'S02E01']
    assert '收藏的系列欄位相符' in group['reasons']
    assert '已有相同作者或創作者資料' in group['reasons']


def test_saved_eagle_parent_is_series_evidence_and_folder_ids_prevent_name_collision(library):
    _app, db, add = library
    signature = 'a' * 64
    folders = {
        'parent': {'name': '星海', 'parent_id': None},
        'other-parent': {'name': '星海', 'parent_id': None},
        'volume-1': {'name': '第一卷', 'parent_id': 'parent'},
        'volume-5': {'name': '第五卷', 'parent_id': 'parent'},
        'separate-3': {'name': '第三卷', 'parent_id': 'other-parent'},
    }
    with db.write_transaction() as conn:
        conn.execute(text("""INSERT INTO catalog_sync_state(source_kind,source_signature,status,synced_at)
            VALUES ('eagle',:signature,'complete','2026-10-01')"""), {'signature': signature})
        conn.execute(text("INSERT INTO runtime_state VALUES ('eagle_mode_folders','2026-10-01',:snapshot)"),
                     {'snapshot': json.dumps({'library': signature, 'folders': folders})})
    first = add('folder-first', '第一卷', kind='album', source='eagle',
                metadata={'source_object': 'folder', 'folder_id': 'volume-1', 'parent_id': 'parent', 'library_signature': signature})
    fifth = add('folder-fifth', '封面筆記', kind='album', source='eagle',
                metadata={'source_object': 'folder', 'folder_id': 'volume-5', 'parent_id': 'parent', 'library_signature': signature})
    add('separate', '第三卷', kind='album', source='eagle',
        metadata={'source_object': 'folder', 'folder_id': 'separate-3', 'parent_id': 'other-parent', 'library_signature': signature})
    group, = preview_series(db)
    assert group['name'] == '星海'
    assert [entry['id'] for entry in group['entries']] == [first, fifth]
    assert [entry['episode'] for entry in group['entries']] == ['第 1 卷', '第 5 卷']
    assert '同一個以系列命名的資料夾' in group['reasons']
    assert 'Eagle 圖集資料夾中的集數' in group['entries'][1]['reason']


def test_management_preview_is_searchable_paged_and_read_only(library):
    app, db, add = library
    for number in range(13):
        add(f'{number}-1', f'系列 {number} 第1卷 <example>', kind='album')
        add(f'{number}-2', f'系列 {number} 第2卷', kind='album')
    client = app.test_client()
    counts = "SELECT (SELECT count(*) FROM smart_collections),(SELECT count(*) FROM catalog_field_values)"
    with db.engine.connect() as conn:
        before = conn.execute(text(counts)).one()
    assert client.get('/library/series-preview/?page=0').status_code == 400
    response = client.get('/library/series-preview/?ui=workbench')
    page = BeautifulSoup(response.data, 'html.parser')
    assert response.status_code == 200
    assert page.select_one('.mode-tabs [aria-current=page]').text == '同系列候選'
    assert len(page.select('.series-preview-group')) == 12
    assert len(page.select('main form[method=post]')) == 12
    assert '已確認的系列' not in page.get_text()
    assert not page.select('table example')
    next_page = client.get(page.select_one('.resource-pagination a')['href'])
    assert [h.text for h in BeautifulSoup(next_page.data, 'html.parser').select('.series-preview h2')] == ['系列 12']
    searched = client.get('/library/series-preview/?' + urlencode({'q': '第２卷'}))
    assert '13 個系列候選' in searched.get_data(as_text=True)
    assert '找不到符合搜尋條件' in client.get('/library/series-preview/?q=missing').get_data(as_text=True)
    with db.engine.connect() as conn:
        assert conn.execute(text(counts)).one() == before


@pytest.mark.parametrize(('width', 'ui'), [(1280, 'baseline'), (1440, 'workbench')])
def test_series_preview_desktop(library, width, ui):
    playwright = pytest.importorskip('playwright.sync_api')
    app, _db, add = library
    add('v1', '《星海》第１卷', kind='album', captured_at='2026-10-01')
    add('v3', '星海 第三卷', kind='album', captured_at='2026-10-03')
    add('v5', '星海 第五卷', kind='album', captured_at='2026-10-05')
    add('e2', 'Field Notes S01E02', folder='Projects/Field Notes')
    add('e10', 'Field Notes S01E10', folder='Projects/Field Notes')
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(channel='chrome')
            page = browser.new_page(viewport={'width': width, 'height': 900})
            base = f'http://127.0.0.1:{server.server_port}'
            assert page.goto(f'{base}/library/series-preview/?ui={ui}').ok
            page.get_by_role('link', name='同系列候選', exact=True).click()
            series = page.get_by_role('region', name='星海')
            assert series.locator('tbody td:first-child').all_text_contents() == ['第 1 卷', '第 3 卷', '第 5 卷']
            assert page.evaluate('document.documentElement.scrollWidth === window.innerWidth')
            if review := os.environ.get('FLOWINONE_REVIEW_DIR'):
                page.screenshot(path=str(Path(review) / f'series-preview-{width}.png'))
            search = page.get_by_role('searchbox', name='搜尋系列或收藏標題')
            search.fill('Field Notes')
            page.keyboard.press('Tab')
            playwright.expect(page.get_by_role('button', name='搜尋', exact=True).last).to_be_focused()
            page.keyboard.press('Enter')
            # Field Notes is already visible before the search navigation.
            page.wait_for_url(lambda url: parse_qs(urlsplit(url).query).get('q') == ['Field Notes'])
            playwright.expect(page.get_by_role('heading', name='Field Notes')).to_be_visible()
            playwright.expect(page.get_by_role('heading', name='星海')).to_have_count(0)
            assert parse_qs(urlsplit(page.url).query).get('ui') == [ui]
            page.get_by_role('link', name='清除搜尋').click()
            playwright.expect(page.get_by_role('heading', name='星海')).to_be_visible()
            browser.close()
    finally:
        server.shutdown()
        thread.join()
