"""Classification management navigation and native form submission recovery."""
from pathlib import Path

import pytest
from bs4 import BeautifulSoup

from run import create_app
from src.flowinone.catalog.sync import CatalogSyncService
from src.flowinone.resource_library.database import get_resource_database


@pytest.fixture
def management_app(tmp_path, monkeypatch):
    monkeypatch.setattr('src.flowinone.web.common.compute_feature_flags', lambda: {'db': True, 'eagle': False, 'chrome': False})
    app = create_app({'TESTING': True, 'FLOWINONE_RESOURCE_DB_PATH': str(tmp_path / 'management.db'),
                      'FLOWINONE_CATALOG_SYNC_INLINE': False})
    db = get_resource_database(Path(app.config['FLOWINONE_RESOURCE_DB_PATH']))
    with db.write_transaction() as conn:
        item = CatalogSyncService(db)._upsert(conn, identity_key='management-fixture', source_kind='local',
                                             source_key='management-fixture', title='Management fixture', item_type='image')
    return app, db, item


def test_settings_and_validation_errors_keep_management_navigation(management_app):
    app, _, item = management_app
    client = app.test_client()
    response = client.get('/library/classification/')
    page = BeautifulSoup(response.data, 'html.parser')
    csrf = page.select_one('input[name="csrf_token"]')['value']
    responses = [response,
        client.post('/library/classification/', data={'csrf_token': csrf, 'action': 'field',
                    'key': 'bad-key', 'label': 'Keep input', 'kind': 'text'}),
        client.post(f'/library/items/{item}/classification/', data={'csrf_token': csrf,
                    'mode_censorship': 'user', 'value_censorship': 'invalid'})]
    assert [result.status_code for result in responses] == [200, 400, 400]
    for result in responses:
        page = BeautifulSoup(result.data, 'html.parser')
        assert page.select_one('a.app-settings[aria-current=page]')['aria-label'] == '設定與管理'
        assert page.select_one('script[src$="/classification_editor.js"]')


@pytest.mark.parametrize('ui,width', [('baseline', 1280), ('baseline', 1440), ('workbench', 1280), ('workbench', 1440)])
@pytest.mark.parametrize('path', ['classification', 'modes'])
def test_settings_slow_response_submits_once_and_still_succeeds(management_app, ui, width, path):
    from threading import Thread
    from urllib.parse import parse_qs
    from werkzeug.serving import make_server
    playwright = pytest.importorskip('playwright.sync_api')
    app, db, _ = management_app
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with playwright.sync_playwright() as p:
            try:
                browser = p.chromium.launch(channel='chrome', headless=True)
            except playwright.Error as exc:
                pytest.skip(f'Chrome required for desktop checks: {exc}')
            page = browser.new_page(viewport={'width': width, 'height': 900})
            page.goto(f'http://127.0.0.1:{server.server_port}/library/{path}/?ui={ui}', wait_until='networkidle')
            form = page.locator('form:has(input[name="action"][value="field"])' if path == 'classification' else '.mode-rules-form')
            if path == 'classification':
                form.locator('[name="key"]').fill('verify_series')
                form.locator('[name="label"]').fill('驗收系列')
                form.locator('[name="kind"]').select_option('text')
            pending = []

            def hold(route):
                if route.request.method == 'POST':
                    pending.append((route, route.fetch(max_redirects=0)))
                else:
                    route.continue_()

            page.route(f'**/library/{path}/**', hold)
            button = form.get_by_role('button', name='儲存欄位' if path == 'classification' else '儲存模式規則')
            button.evaluate('(node)=>node.scrollIntoView({block:"center",behavior:"instant"})')
            bounds = button.bounding_box()
            x, y = bounds['x'] + bounds['width'] / 2, bounds['y'] + bounds['height'] / 2
            page.mouse.click(x, y)
            page.wait_for_timeout(200)
            page.mouse.click(x, y)
            page.wait_for_timeout(200)
            assert len(pending) == 1
            payload = parse_qs(pending[0][0].request.post_data)
            if path == 'classification':
                assert payload['action'] == ['field'] and payload['key'] == ['verify_series']
            else:
                assert 'nsfw_tags' in payload
            with page.expect_navigation(wait_until='networkidle'):
                pending[0][0].fulfill(response=pending[0][1])
            assert page.locator('.resource-alert.is-success').is_visible()
            assert page.locator('html').get_attribute('data-ui') == ui
            page.go_back(wait_until='networkidle')
            assert page.get_by_role('button', name='儲存欄位' if path == 'classification' else '儲存模式規則').is_enabled()
            browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=3)


def test_mode_rules_page_loads_submit_guard(management_app):
    app, _, _ = management_app
    page = BeautifulSoup(app.test_client().get('/library/modes/?ui=workbench').data, 'html.parser')
    assert page.select_one('script[src$="/classification_editor.js"]')
    assert page.select_one('.mode-rules-form')
