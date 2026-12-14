"""Real desktop editing plus server contracts for classification management."""
from pathlib import Path

import pytest
from bs4 import BeautifulSoup
from sqlalchemy import text

from run import create_app
from src.flowinone.catalog.classification import ClassificationService, import_metadata
from src.flowinone.catalog.inventory import InventoryService
from src.flowinone.catalog.sync import CatalogSyncService
from src.flowinone.resource_library.database import get_resource_database


@pytest.fixture
def classification_app(tmp_path, monkeypatch):
    monkeypatch.setattr('src.flowinone.web.common.compute_feature_flags', lambda: {'db': True, 'eagle': False, 'chrome': False})
    app = create_app({'TESTING': True, 'FLOWINONE_RESOURCE_DB_PATH': str(tmp_path / 'ui.db'),
        'FLOWINONE_CATALOG_SYNC_INLINE': False, 'FLOWINONE_RESOURCE_LINK_THUMBNAILS': False})
    db = get_resource_database(Path(app.config['FLOWINONE_RESOURCE_DB_PATH']))
    with db.write_transaction() as conn:
        item = CatalogSyncService(db)._upsert(conn, identity_key='classification-ui', source_kind='local',
            source_key='ui-item', item_type='image', title='分類測試項目', description='國家：日本\nCode：S01',
            original_url='https://example.com/work')
        import_metadata(conn, item, source='eagle:ui-item', description='國家：日本\nCode：S01', url='https://example.com/work')
    return app, db, item


def token(client, url):
    return BeautifulSoup(client.get(url).data, 'html.parser').select_one('input[name="csrf_token"]')['value']


def test_settings_mapping_reparse_api_overrides_and_validation(classification_app):
    app, db, item = classification_app
    client = app.test_client()
    page = '/library/classification/'
    csrf = token(client, page)
    assert client.post(page, data={'action': 'field'}).status_code == 403
    assert client.post(page, data={'csrf_token': csrf, 'action': 'field', 'key': 'series', 'label': '系列', 'kind': 'text'}).status_code == 302
    assert client.post(page, data={'csrf_token': csrf, 'action': 'mapping', 'domain': 'example.com', 'source_label': 'Code', 'field_key': 'series'}).status_code == 302
    item_data = InventoryService(db).get(item)
    assert item_data['classification']['own']['series']['values'] == ['S01']
    assert item_data['description'] == '國家：日本\nCode：S01'
    result = client.patch(f'/api/catalog/items/{item}/classification', json={'values': {'country': ['台灣']}, 'tags': ['個人']})
    assert result.status_code == 200
    assert result.json['classification']['own']['country']['values'] == ['台灣']
    assert client.patch(f'/api/catalog/items/{item}/classification', json={'values': {'country': 'bad'}}).status_code == 400
    assert client.patch(f'/api/catalog/items/{item}/classification', json={'values': {'people': ['不應儲存']}, 'tags': [1]}).status_code == 400
    assert client.post(page, data={'csrf_token': csrf, 'action': 'reparse'}).status_code == 302
    assert InventoryService(db).get(item)['classification']['own']['country']['values'] == ['台灣']
    for url in ['/library/?attribute=bad', '/navigator/?attribute=bad', '/api/catalog/items?attribute=bad']:
        assert client.get(url).status_code == 400
    assert client.get('/api/catalog/classification').status_code == 200
    response = client.get('/library/?attribute=country=台灣&source=local')
    assert response.status_code == 200
    assert len(BeautifulSoup(response.data, 'html.parser').select('[data-inventory-item]')) == 1


def test_editor_error_preserves_inputs_and_source_reset(classification_app):
    app, db, item = classification_app
    client = app.test_client()
    url = f'/library/items/{item}/'
    csrf = token(client, url)
    endpoint = url + 'classification/'
    response = client.post(endpoint, data={'csrf_token': csrf, 'mode_censorship': 'user', 'value_censorship': 'bad', 'personal_tags': '保留輸入'})
    assert response.status_code == 400
    page = BeautifulSoup(response.data, 'html.parser')
    assert page.select_one('[name="personal_tags"]').text == '保留輸入'
    assert page.select_one('[role="alert"]')
    response = client.post(endpoint, data={'csrf_token': csrf, 'mode_country': 'user', 'value_country': '<script>unsafe</script>', 'personal_tags': '標籤'})
    assert response.status_code == 302
    page = BeautifulSoup(client.get(url).data, 'html.parser')
    assert not page.select('.classification-summary script')
    assert '<script>unsafe</script>' in page.select_one('.classification-summary').get_text()
    assert client.post(endpoint, data={'csrf_token': csrf, 'mode_country': 'source'}).status_code == 302
    assert InventoryService(db).get(item)['classification']['own']['country']['values'] == ['日本']


@pytest.mark.parametrize('width', [1280, 1440])
@pytest.mark.parametrize('ui', ['baseline', 'workbench'])
def test_classification_desktop_edit_filter_and_columns(classification_app, width, ui):
    from threading import Thread
    from werkzeug.serving import make_server
    playwright = pytest.importorskip('playwright.sync_api')
    app, db, item = classification_app
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(channel='chrome', headless=True)
            page = browser.new_page(viewport={'width': width, 'height': 900})
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            base = f'http://127.0.0.1:{server.server_port}'
            page.goto(f'{base}/library/classification/?ui={ui}', wait_until='networkidle')
            page.screenshot(path=f'/tmp/flowinone-classification-{ui}-{width}-settings.png', full_page=True)
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            field_form = page.locator('form').filter(has=page.locator('input[name="action"][value="field"]'))
            field_form.locator('[name="key"]').fill('series')
            field_form.locator('[name="label"]').fill('系列')
            field_form.locator('[name="kind"]').select_option('text')
            field_form.get_by_role('button', name='儲存欄位').click()
            page.wait_for_load_state('networkidle')
            mapping = page.locator('form').filter(has=page.locator('input[name="action"][value="mapping"]'))
            mapping.locator('[name="domain"]').fill('example.com')
            mapping.locator('[name="source_label"]').fill('Code')
            mapping.locator('[name="field_key"]').select_option('series')
            mapping.get_by_role('button', name='儲存網站對應').click()
            page.wait_for_load_state('networkidle')
            page.goto(f'{base}/library/items/{item}/?ui={ui}', wait_until='networkidle')
            assert 'S01' in page.locator('.classification-summary').inner_text()
            page.locator('.classification-editor > summary').click()
            page.locator('[name="mode_country"]').select_option('user')
            page.locator('[name="value_country"]').fill('台灣')
            page.locator('[name="mode_censorship"]').select_option('user')
            page.locator('[name="value_censorship"]').select_option('無碼')
            page.get_by_role('button', name='儲存分類', exact=True).click()
            page.wait_for_load_state('networkidle')
            assert '台灣' in page.locator('.classification-summary').inner_text()
            page.screenshot(path=f'/tmp/flowinone-classification-{ui}-{width}-detail.png', full_page=True)
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            page.goto(f'{base}/library/?ui={ui}', wait_until='networkidle')
            page.locator('select[name="attribute"]').filter(has=page.locator('option[value="country=台灣"]')).select_option('country=台灣')
            page.get_by_role('button', name='套用', exact=True).click()
            page.wait_for_load_state('networkidle')
            assert page.locator('[data-inventory-item]').count() == 1
            page.screenshot(path=f'/tmp/flowinone-classification-{ui}-{width}-table.png', full_page=True)
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            page.locator('.inventory-column-options > summary').click()
            toggle = page.locator('[data-inventory-column-toggle="field_country"]')
            toggle.uncheck()
            assert page.locator('th[data-inventory-column="field_country"]').is_hidden()
            page.reload(wait_until='networkidle')
            assert page.locator('th[data-inventory-column="field_country"]').is_hidden()
            page.locator('[data-inventory-detail]').click()
            page.locator('[data-inventory-dialog] .classification-summary').wait_for()
            page.keyboard.press('Escape')
            assert not page.locator('[data-inventory-dialog]').is_visible()
            page.goto(f'{base}/navigator/?source=local&mode=h&attribute=country%3D%E5%8F%B0%E7%81%A3&ui={ui}', wait_until='networkidle')
            assert page.locator('[data-navigator-item]').count() == 1
            page.locator('[data-gallery-detail-open]').first.click()
            page.locator('[data-gallery-detail-classification]').get_by_text('台灣', exact=False).wait_for()
            assert '人工覆寫' in page.locator('[data-gallery-detail-classification]').inner_text()
            page.keyboard.press('Escape')
            assert not errors
            browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=3)
