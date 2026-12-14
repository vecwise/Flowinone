"""Album credit staging preserves evidence and keeps approval separate from publishing."""

from threading import Thread

import pytest
from bs4 import BeautifulSoup
from sqlalchemy import text
from werkzeug.serving import make_server

from src.flowinone.app import create_app
from src.flowinone.catalog import album_credit_review, eagle_library
from src.flowinone.catalog.album_credit_review import AlbumCreditReviewService, note_credits, refresh_after_eagle_sync
from src.flowinone.catalog.albums import album_source_key
from src.flowinone.catalog.sync import CatalogSyncService
from src.flowinone.resource_library.database import get_resource_database


def test_explicit_roles_and_preserved_source_values():
    assert note_credits('Imported from https://example.invalid/comic/artist-name') == {}
    assert note_credits('{"author":"Generic page author","uploader":"Uploader"}') == {}
    assert note_credits('{"models":["Jane Doe","unknown","Jane Doe"],"tags":["name"]}') == {
        ('model', 'Jane Doe'): [{'field': 'models', 'value': ['Jane Doe', 'unknown', 'Jane Doe']}],
    }
    assert note_credits('類型：漫畫\n作者：原作者甲\n作畫：繪者乙\n模特：樣例') == {
        ('author', '原作者甲'): [{'field': '作者', 'value': '原作者甲'}],
        ('author', '繪者乙'): [{'field': '作畫', 'value': '繪者乙'}],
    }


@pytest.fixture
def review_library(tmp_path, monkeypatch):
    path = tmp_path / 'catalog.sqlite3'
    database = get_resource_database(path)
    app = create_app({'TESTING': True, 'FLOWINONE_RESOURCE_DB_PATH': str(path)})
    source = {'identity': 'review-library', 'version': '1'}
    signature = eagle_library.source_signature(source)
    folders = {
        'photo': {'description': '{"models":["模特甲","模特乙"]}'},
        'comic': {'description': '類型：漫畫\n作者：作者丙'},
        'url-only': {'description': 'Imported from https://example.invalid/creator'},
        'blank': {'description': ''},
    }
    monkeypatch.setattr(album_credit_review, 'get_eagle_catalog_source', lambda **_: source)
    monkeypatch.setattr(album_credit_review, 'get_eagle_catalog_folders', lambda **_: (signature, folders))
    monkeypatch.setattr(eagle_library, 'get_eagle_catalog_source', lambda **_: source)
    eagle_library.EagleLibraryService(database).pin(source['identity'])
    sync = CatalogSyncService(database)
    with database.write_transaction() as conn:
        ids = {}
        for key, title in (('photo', '樣本攝影圖集'), ('comic', '樣本漫畫'), ('url-only', '只有來源'), ('blank', '沒有備註')):
            ids[key] = sync._upsert(conn, identity_key=f'eagle-folder:{signature}:{key}', title=title,
                source_kind='eagle', source_key=album_source_key(signature, key), item_type='album',
                metadata={'source_object': 'folder', 'library_signature': signature, 'folder_id': key})
    return app, database, folders, ids


def test_scan_and_saved_decisions_do_not_publish_and_survive_rescan(review_library):
    app, database, folders, ids = review_library
    result = app.test_cli_runner().invoke(args=['catalog-album-credit-scan'])
    assert result.exit_code == 0, result.output
    assert "'notes': 3" in result.output and "'author': 1" in result.output

    client = app.test_client()
    url = '/library/album-credit-review/?role=author'
    content = client.get(url)
    assert content.status_code == 200
    doc = BeautifulSoup(content.data, 'html.parser')
    form = doc.select_one('form[aria-label="儲存署名核對決定"]')
    assert '作者丙' in form.get_text()
    assert form.select_one('th[scope=row] a')['href'].startswith(f'/albums/{ids["comic"]}/?')
    record_id = form.select_one('[name=record_id]')['value']
    revision = form.select_one(f'[name=revision_{record_id}]')['value']
    response = client.post(url, data={'csrf_token': form.select_one('[name=csrf_token]')['value'],
        'record_id': record_id, f'revision_{record_id}': revision, f'decision_{record_id}': 'approved',
        f'person_{record_id}': 'A01'}, follow_redirects=True)
    assert response.status_code == 200 and '已儲存 1 筆核對決定' in response.text

    service = AlbumCreditReviewService(database)
    service.scan()
    approved = service.page(role='author', decision='approved', search='', page=1)['rows']
    assert [(r['credited_name'], r['person_choice']) for r in approved] == [('作者丙', 'A01')]
    # An edited role field is new evidence even if one of the names stayed the same.
    folders['comic']['description'] = '類型：漫畫\n作者：作者丙、作者丁'
    service.scan()
    assert not service.page(role='author', decision='approved', search='', page=1)['rows']
    assert service.page(role='author', decision='pending', search='', page=1)['count'] == 2
    with database.engine.connect() as conn:
        assert conn.execute(text('SELECT count(*) FROM item_people')).scalar_one() == 0
        assert conn.execute(text('SELECT count(*) FROM processing_jobs')).scalar_one() == 0


def test_filename_rules_keep_raw_evidence_and_preserve_confirmed_note_decisions(review_library):
    _, database, folders, ids = review_library
    service = AlbumCreditReviewService(database)
    service.scan()
    previous = service.page(role='model', decision='pending', search='模特甲', page=1)['rows'][0]
    service.save([(previous['id'], previous['revision'], 'approved', 'P01')])
    folders['photo']['name'] = '模特甲 的圖集'
    first = {'action': 'save', 'rule_id': '', 'role': 'model', 'name': '模特甲', 'keywords': '模特甲'}
    stats = service.scan(rule_edit=first, rules_revision='')
    assert stats['filename_hits'] == 1 and stats['filename_only'] == 0
    reviewed = service.page(role='model', decision='approved', search='', page=1)
    assert reviewed['rows'][0]['person_choice'] == 'P01'
    assert reviewed['rows'][0]['evidence'][1]['value'] == '模特甲 的圖集'

    sync = CatalogSyncService(database)
    with database.write_transaction() as conn:
        member = sync._upsert(conn, identity_key='eagle:member', source_key='member',
                             source_kind='eagle', item_type='image', title='別名示範-01.jpg')
        conn.execute(text('INSERT INTO catalog_album_members VALUES(:album,:member)'),
                     {'album': ids['blank'], 'member': member})
    second = {'action': 'save', 'rule_id': '', 'role': 'model', 'name': '範例丙',
              'keywords': '範例丙\n別名示範\n範例丙'}
    stats = service.scan(rule_edit=second, rules_revision=reviewed['stats']['rules_revision'])
    assert stats['filename_hits'] == 2 and stats['filename_only'] == 1
    candidate = service.page(role='model', decision='pending', search='別名示範', page=1)
    assert candidate['count'] == 1 and candidate['rows'][0]['credited_name'] == '範例丙'
    assert candidate['rows'][0]['evidence'] == [{'field': '成員檔名', 'keyword': '別名示範',
                                                'matches': 1, 'value': '別名示範-01.jpg'}]
    # Future scans use stored rules, including on an album with no description.
    with database.write_transaction() as conn:
        conn.execute(text("UPDATE catalog_items SET title='範例丙-02.jpg' WHERE id=:id"), {'id': member})
        scan = candidate['stats']
        refresh_after_eagle_sync(conn, scan['library_signature'], folders)
    candidate = service.page(role='model', decision='pending', search='範例丙', page=1)
    assert candidate['rows'][0]['evidence'][0]['value'] == '範例丙-02.jpg'
    rule = candidate['stats']['rules'][1]
    with pytest.raises(ValueError, match='另一個署名'):
        service.scan(rule_edit={**second, 'name': '其他署名'}, rules_revision=candidate['stats']['rules_revision'])
    service.scan(rule_edit={**second, 'action': 'delete', 'rule_id': rule['id']},
                 rules_revision=candidate['stats']['rules_revision'])
    assert service.page(role='model', decision='pending', search='範例丙', page=1)['count'] == 0
    with database.engine.connect() as conn:
        assert conn.execute(text('SELECT count(*) FROM item_people')).scalar_one() == 0


def test_publish_creates_or_links_only_approved_roles_and_survives_rescan(review_library, monkeypatch):
    from src.eagle_api.client import EagleClient

    monkeypatch.setattr(EagleClient, "update_folder", lambda *_args, **_kwargs: pytest.fail("Attempted an Eagle write"))
    _, database, folders, ids = review_library
    service = AlbumCreditReviewService(database)
    service.scan()
    model = service.page(role='model', decision='pending', search='模特甲', page=1)['rows'][0]
    author = service.page(role='author', decision='pending', search='', page=1)['rows'][0]
    with pytest.raises(ValueError, match='重新掃描並確認'):
        service.publish(model['id'], model['revision'], '')
    service.save([(x['id'], x['revision'], 'approved', '') for x in (model, author)])
    model = service.page(role='model', decision='approved', search='', page=1)['rows'][0]
    author = service.page(role='author', decision='approved', search='', page=1)['rows'][0]
    with pytest.raises(ValueError, match='找不到這個人物 ID'):
        service.publish(model['id'], model['revision'], 'unresolved-code')
    original_photo = folders['photo']['description']
    assert service.publish(model['id'], model['revision'], '')
    assert folders['photo']['description'] == original_photo
    published = service.page(role='model', decision='published', search='', page=1)['rows'][0]
    person_id = published['published_person_id']
    assert published['published_name'] == '模特甲'
    assert not service.publish(model['id'], model['revision'], '')

    original = folders['comic']['description']
    folders['comic']['description'] = original + '、作者丁'
    with pytest.raises(ValueError, match='署名依據已變更'):
        service.publish(author['id'], author['revision'], person_id)
    folders['comic']['description'] = original
    assert service.publish(author['id'], author['revision'], person_id)
    assert folders['comic']['description'] == original
    folders['comic']['description'] = '類型：漫畫\n作者：作者丁'
    service.scan()
    folders['comic']['description'] = original
    service.scan()
    assert service.page(role='author', decision='published', search='', page=1)['count'] == 1
    with database.engine.connect() as conn:
        linked = conn.execute(text("SELECT catalog_item_id,person_id,source FROM item_people")).all()
        assert set(linked) == {(ids['photo'], person_id, 'user'), (ids['comic'], person_id, 'user')}
        assert conn.execute(text('SELECT count(*) FROM people')).scalar_one() == 1
        trace = conn.execute(text("""SELECT r.role,p.evidence_json FROM catalog_album_credit_publications p
                                      JOIN catalog_album_credit_reviews r ON r.id=p.review_id""")).all()
        assert {role for role, _ in trace} == {'model', 'author'}
        assert conn.execute(text('SELECT count(*) FROM processing_jobs')).scalar_one() == 0


@pytest.mark.parametrize('width', [1280, 1440])
def test_review_desktop(review_library, width, tmp_path):
    playwright = pytest.importorskip('playwright.sync_api')
    app, database, _, _ = review_library
    AlbumCreditReviewService(database).scan()
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with playwright.sync_playwright() as runtime:
            browser = runtime.chromium.launch(channel='chrome', headless=True)
            page = browser.new_page(viewport={'width': width, 'height': 900})
            page.goto(f'http://127.0.0.1:{server.server_port}/library/')
            page.get_by_role('link', name='圖集署名待確認').click()
            playwright.expect(page.get_by_role('heading', name='圖集署名待確認')).to_be_visible()
            playwright.expect(page.get_by_role('table', name='署名候選').locator('tbody tr')).to_have_count(3)
            assert page.locator('.album-credit-review').evaluate('(el) => el.scrollWidth <= el.clientWidth')
            page.screenshot(path=tmp_path / f'album-credit-{width}.png')
            page.get_by_role('combobox', name='模特甲的核對決定').select_option('approved')
            page.get_by_role('textbox', name='模特甲的同人代號或人物 ID').fill('P001')
            page.get_by_role('button', name='儲存本頁決定').press('Enter')
            playwright.expect(page.locator('.album-credit-review').get_by_role('status')).to_contain_text(
                '已儲存 1 筆核對決定')
            playwright.expect(page.get_by_role('table', name='署名候選').locator('tbody tr')).to_have_count(2)
            page.locator('#filename-rules summary').press('Enter')
            rule_form = page.get_by_role('form', name='新增檔名比對規則')
            rule_form.get_by_label('建議署名').fill('新的模特')
            rule_form.get_by_label('比對字串（每行一個）').fill('攝影圖集\n模特別名')
            rule_form.get_by_role('button', name='新增並比對').click()
            playwright.expect(page.locator('#filename-rules').get_by_role('status')).to_contain_text('1 筆候選命中規則')
            assert page.locator('#filename-rules').evaluate('(el) => el.scrollWidth <= el.clientWidth')
            playwright.expect(page.get_by_text('圖集名稱包含「攝影圖集」')).to_be_visible()
            page.locator('#filename-rules').screenshot(path=tmp_path / f'album-rule-{width}.png')
            page.get_by_label('核對狀態').select_option('approved')
            with page.expect_navigation():
                page.get_by_role('button', name='套用篩選').click()
            person = page.get_by_role('textbox', name='模特甲的同人代號或人物 ID')
            playwright.expect(person).to_have_value('P001')
            person.select_text()
            person.press('Backspace')
            playwright.expect(person).to_have_value('')
            page.get_by_role('button', name='寫入人物關聯').click()
            playwright.expect(page.locator('.album-credit-review').get_by_role('status')).to_contain_text(
                '已寫入人物關聯')
            playwright.expect(page.get_by_role('table', name='署名候選').locator('tbody tr')).to_have_count(1)
            assert page.locator('.album-credit-review').evaluate('(el) => el.scrollWidth <= el.clientWidth')
            page.screenshot(path=tmp_path / f'album-published-{width}.png')
            browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=5)
