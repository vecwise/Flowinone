"""Offline management writes against a synthetic library and the real Catalog sync."""
import json
import os
from pathlib import Path
from threading import Thread

import pytest
from bs4 import BeautifulSoup
from playwright.sync_api import expect, sync_playwright
from sqlalchemy import text
from werkzeug.serving import make_server
from card_menu_checks import check_outside_clicks

from src.eagle_api.client import EagleAdminClient
from src.flowinone.catalog.sync import CatalogSyncService
from test_eagle_albums import album, albums


@pytest.fixture
def library(albums, monkeypatch):
    app, client, db, sync, catalog, source, folders, items, *_ = albums
    target = next(item for item in items if item['id'] == 'page-1')
    next(item for item in items if item['id'] == 'video').update(ext='mp4', original_url='https://publisher.test/gallery/42')
    target.update(folders=['work', 'child'], original_url='https://publisher.test/gallery/42', modified_at='2')
    assert sync.sync(['eagle'])['eagle']['status'] == 'complete'
    writes = []
    flags = {}

    def folder(key, offset, limit):
        rows = [dict(row, thumbnail_route='/static/default_thumbnail.svg', description='Fixture notes')
                for row in items if row['id'] in ('page-1', 'video') and key in row['folders']]
        return {'name': folders[key]['name'], 'category': 'folder'}, rows

    def fake_request(self, endpoint, method='GET', payload=None):
        row = next((row for row in items if row['id'] == payload['id']), None)
        if endpoint == 'item/get':
            return {'status': 'success', 'data': {'data': [row] if row else []}}
        assert endpoint == 'item/update' and method == 'POST'
        if 'folders' in payload:
            assert payload == {'id': row['id'], 'folders': [key for key in row['folders'] if key != 'work']}
            writes.append(('detach', row['id']))
            row.update(folders=payload['folders'])
            return {'status': 'success', 'data': dict(row)}
        assert payload == {'id': row['id'], 'isDeleted': True}
        writes.append(row['id'])
        if flags.get('reject'):
            return {'status': 'error'}
        items.remove(row)
        return {'status': 'success', 'data': dict(row, isDeleted=True)}

    monkeypatch.setattr(EagleAdminClient, 'request', fake_request)
    monkeypatch.setattr('src.flowinone.web.eagle.get_eagle_images_by_folderid', folder)
    monkeypatch.setattr('src.flowinone.web.eagle.get_subfolders_info', lambda _: [])
    return app, client, db, catalog, source, target, writes, flags


def image_count(catalog):
    origin = catalog.get(album(catalog)["id"])["origins"][0]
    return json.loads(origin["metadata_json"])["image_count"]


def test_trash_checks_scope_confirmation_and_sync_failure(library, monkeypatch):
    _, client, _, catalog, source, target, writes, flags = library
    url = '/EAGLE_folder/work/'
    soup = BeautifulSoup(client.get(url).data, 'html.parser')
    book_id = album(catalog)['id']
    original = client.get(f'/albums/{book_id}/original?mode=general')
    assert original.get_json() == {'url': target['original_url']}
    ticket = soup.select_one('#item-page-1 [data-trash-ticket]')['data-trash-ticket']
    csrf = soup.select_one('[data-trash-dialog] [name=csrf_token]')['value']

    def post(phase, value, folder='work', action='trash'):
        return client.post(f'/EAGLE_folder/{folder}/trash', data={
            'phase': phase, 'ticket': value, 'csrf_token': csrf, 'action': action})

    assert client.post(url + 'trash', data={'phase': 'preview', 'ticket': ticket}).status_code == 403
    assert post('confirm', ticket).status_code == 400
    assert post('preview', ticket, 'other').status_code == 400
    assert post('preview', 'invalid').status_code == 409
    checked = post('preview', ticket).get_json()['ticket']
    assert post('confirm', checked, action='detach').status_code == 409
    detach = post('preview', ticket, action='detach').get_json()['ticket']
    assert post('confirm', detach).status_code == 409
    assert post('preview', ticket, action='other').status_code == 400
    assert client.post('/EAGLE_item/trash', data={
        'phase': 'preview', 'ticket': ticket, 'csrf_token': csrf}).status_code == 400
    target['ext'] = 'pdf'
    assert post('confirm', checked).status_code == 409
    target['ext'] = 'jpg'
    target['folders'].remove('child')
    assert post('confirm', checked).status_code == 409
    target['folders'].append('child')
    original = source['identity']
    source['identity'] = 'other-library'
    assert post('confirm', checked).status_code == 409
    source['identity'] = original
    assert not writes
    flags['reject'] = True
    assert post('confirm', checked).status_code == 502
    assert image_count(catalog) == 100
    flags.clear()
    monkeypatch.setattr(CatalogSyncService, 'sync', lambda *args: {'eagle': {'status': 'failed'}})
    result = post('confirm', checked)
    assert result.status_code == 502 and result.get_json()['synced'] is False
    assert post('confirm', checked).status_code == 409
    assert writes == ['page-1', 'page-1']


def test_detach_last_folder_keeps_asset(library):
    _, client, db, catalog, _, target, writes, _ = library
    target['folders'] = ['work']
    soup = BeautifulSoup(client.get('/EAGLE_folder/work/').data, 'html.parser')
    data = dict(phase='preview', action='detach',
                ticket=soup.select_one('#item-page-1 [data-detach-ticket]')['data-detach-ticket'],
                csrf_token=soup.select_one('[data-trash-dialog] [name=csrf_token]')['value'])
    preview = client.post('/EAGLE_folder/work/trash', data=data).get_json()
    assert preview['count'] == 1 and not writes
    data.update(phase='confirm', ticket=preview['ticket'])
    assert client.post('/EAGLE_folder/work/trash', data=data).json == {'synced': True}
    assert target['folders'] == [] and writes == [('detach', 'page-1')]
    assert image_count(catalog) == 99
    with db.engine.connect() as conn:
        assert conn.scalar(text("SELECT stale FROM catalog_origins WHERE source_key='page-1'")) == 0


@pytest.mark.parametrize(('width', 'ui'), [(1280, 'workbench'), (1440, 'baseline')])
def test_eagle_card_actions_desktop(library, width, ui):
    app, _, db, catalog, _, target, writes, _ = library
    book = album(catalog)
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f'http://127.0.0.1:{server.server_port}'
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel='chrome')
            page = browser.new_context(viewport={'width': width, 'height': 900}).new_page()
            page.context.grant_permissions(['clipboard-write', 'clipboard-read'])
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.goto(f'{base}/albums/{book["id"]}/?mode=general&source=eagle&ui={ui}')
            expect(page.locator('[data-trash-ticket]')).to_have_count(0)
            card = page.locator('.gallery-card').first

            def menu():
                card.hover()
                card.locator('.gallery-card-more summary').click()
                return card.locator('.gallery-card-more-actions')

            def review(name, element):
                if directory := os.environ.get('FLOWINONE_REVIEW_DIR'):
                    element.screenshot(path=str(Path(directory) / f'{name}-{width}.png'))

            actions = menu()
            expect(actions.locator('[href="eagle://item/page-1"]')).to_have_count(1)
            expect(actions.locator('[href*="/EAGLE_folder/"]').first).to_have_count(1)
            actions.locator('[data-card-copy]').click()
            assert page.evaluate('navigator.clipboard.readText()') == target['original_url']
            menu().locator('[data-card-preview]').click()
            expect(page.locator('[data-gallery-detail-content]')).to_be_visible()
            page.keyboard.press('Escape')
            menu().locator('[data-card-related]').click()
            dialog = page.locator('[data-card-dialog]')
            expect(dialog).to_be_visible()
            expect(dialog).not_to_contain_text('正在尋找')
            expect(dialog).not_to_contain_text('無法取得')
            page.keyboard.press('Escape')
            page.goto(f'{base}/EAGLE_folder/work/?mode=general&ui={ui}')
            card = page.locator('#item-page-1')
            check_outside_clicks(page, card)
            actions = menu()
            expect(actions).not_to_contain_text('Fixture notes')
            expect(actions.locator('[href*="/EAGLE_folder/child/"]')).to_be_visible()
            review('management', actions)
            actions.locator('[data-card-preview]').click()
            expect(dialog).to_contain_text('Fixture notes')
            page.keyboard.press('Escape')
            menu().locator('[data-card-hide]').click()
            expect(card).to_be_hidden()
            other = page.context.new_page()
            other.goto(page.url)
            expect(other.locator('#item-page-1')).to_have_count(0)
            expect(other.locator('#item-video')).to_be_visible()
            other.close()
            page.get_by_role('button', name='復原', exact=True).click()
            expect(card).to_be_visible()
            page.reload()
            expect(card).to_be_visible()
            menu().locator('[data-trash-ticket]').click()
            trash = page.locator('[data-trash-dialog]')
            expect(trash).to_contain_text('2 個 Eagle 資料夾')
            expect(trash).to_contain_text('1.jpg')
            review('confirm', trash)
            trash.get_by_role('button', name='取消').click()
            expect(card).to_be_visible()
            assert not writes
            menu().locator('[data-trash-ticket]').click()
            with page.expect_navigation():
                trash.get_by_role('button', name='移至垃圾桶').click()
            expect(card).to_have_count(0)
            assert writes == ['page-1']
            assert image_count(catalog) == 99
            assert album(catalog)['thumbnail_ref'].endswith('?page=2')
            with db.engine.connect() as conn:
                assert conn.scalar(text("SELECT stale FROM catalog_origins WHERE source_key='page-1'")) == 1
            card = page.locator('#item-video')
            menu().locator('[data-trash-ticket]').click()
            with page.expect_navigation():
                trash.get_by_role('button', name='移至垃圾桶').click()
            assert writes == ['page-1', 'video']
            expect(card).to_have_count(0)
            assert not errors
            browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=3)
        server.server_close()


@pytest.mark.parametrize(('width', 'ui'), [(1280, 'workbench'), (1440, 'baseline')])
def test_desktop_detach_then_catalog_trash_and_restore(library, albums, width, ui):
    app, _, db, catalog, _, target, writes, _ = library
    sync, items = albums[3], albums[7]
    with db.write_transaction() as conn:
        ident = conn.scalar(text("SELECT catalog_item_id FROM catalog_origins WHERE source_key='page-1'"))
        bookmark = sync._upsert(conn, identity_key='retained', source_kind='bookmarks', source_key='retained',
            item_type='bookmark', title='Saved', original_url=target['original_url'], detail_uri=target['original_url'])
        sync._sync_local_rows(conn, [{'item_id': 'retained-file', 'item_type': 'video', 'name': 'Local copy',
                                    'relative_path': 'saved.mp4', 'source_url': target['original_url']}])
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f'http://127.0.0.1:{server.server_port}'
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel='chrome')
            page = browser.new_page(viewport={'width': width, 'height': 900})
            page.set_default_timeout(8000)
            page.goto(f'{base}/EAGLE_folder/work/?mode=general&ui={ui}')
            card = page.locator('#item-page-1')
            card.hover()
            card.locator('.gallery-card-more summary').click()
            card.get_by_role('button', name='移出目前資料夾').click()
            dialog = page.locator('[data-trash-dialog]')
            expect(dialog).to_contain_text('保留 Eagle 素材及其他 1 個資料夾')
            assert not writes
            with page.expect_navigation():
                dialog.get_by_role('button', name='移出資料夾', exact=True).click()
            expect(card).to_have_count(0)
            assert target['folders'] == ['child'] and writes == [('detach', 'page-1')]
            assert image_count(catalog) == 99
            page.goto(f'{base}/navigator/?source=eagle&media=image&q=1.jpg&mode=general&ui={ui}')
            card = page.locator(f'#item-{ident}')
            card.hover()
            card.locator('.gallery-card-more summary').click()
            expect(card.locator('[data-detach-ticket]')).to_have_count(0)
            card.get_by_role('button', name='移至 Eagle 垃圾桶').click()
            expect(dialog).to_contain_text('1 個 Eagle 資料夾')
            with page.expect_navigation():
                dialog.get_by_role('button', name='移至垃圾桶').click()
            expect(card).to_have_count(0)
            assert writes == [('detach', 'page-1'), 'page-1']
            with db.engine.connect() as conn:
                assert conn.scalar(text("SELECT count(*) FROM catalog_origins WHERE stale=0 AND "
                                        "(catalog_item_id=:bookmark OR source_key='retained-file')"),
                                   {'bookmark': bookmark}) == 2
            items.append(target)
            assert sync.sync(['eagle'])['eagle']['status'] == 'complete'
            page.reload()
            expect(card).to_be_visible()
            browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=3)
        server.server_close()
