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
def classification_app(tmp_path, monkeypatch, automatic_local):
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
            page.locator('[data-country-filter] summary').click()
            page.locator('[data-country-filter]').get_by_role('checkbox', name='台灣', exact=True).check()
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
            page.goto(f'{base}/navigator/?source=local&mode=nsfw&attribute=country%3D%E5%8F%B0%E7%81%A3&ui={ui}', wait_until='networkidle')
            assert page.locator('[data-navigator-item]').count() == 1
            card = page.locator('[data-navigator-item]')
            card.hover()
            card.get_by_role('button', name='快速預覽：分類測試項目').click()
            page.locator('[data-gallery-detail-management] > summary').click()
            page.locator('[data-gallery-detail-classification]').get_by_text('台灣', exact=False).wait_for()
            assert '人工覆寫' in page.locator('[data-gallery-detail-classification]').inner_text()
            page.keyboard.press('Escape')
            assert not errors
            browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=3)


def seed_country_filters(db):
    with db.write_transaction() as conn:
        for key, countries in [('taiwan', '台灣'), ('both', '日本、台灣'), ('unknown', '')]:
            item = CatalogSyncService(db)._upsert(conn, identity_key='country-ui-' + key,
                source_kind='local', source_key=key, item_type='image', title='國家篩選 ' + key)
            import_metadata(conn, item, source='eagle:' + key, description='國家：' + countries)


@pytest.mark.parametrize('ui', ['baseline', 'workbench'])
def test_member_country_column_distinguishes_distribution_from_effective_values(classification_app, ui):
    app, db, _ = classification_app
    with db.write_transaction() as conn:
        sync = CatalogSyncService(db)
        album = sync._upsert(conn, identity_key='column-album', source_kind='eagle',
            source_key='column-album', item_type='album', title='成員國家欄測試')
        children = [sync._upsert(conn, identity_key='column-child-' + str(i), source_kind='eagle',
            source_key='column-child-' + str(i), item_type='image', title='成員 ' + str(i)) for i in range(3)]
        conn.execute(text('INSERT INTO catalog_album_members VALUES(:a,:m)'),
                     [{'a': album, 'm': child} for child in children])
    service = ClassificationService(db)
    service.update(children[0], {'country': ['馬來西亞']})
    service.update(children[1], {'country': ['越南']})
    client = app.test_client()

    def cell(scope='members', filtered=True):
        params = [('q', '成員國家欄測試'), ('type', 'album'), ('attribute_scope', scope), ('ui', ui)]
        if filtered:
            params += [('attribute', 'country=馬來西亞'), ('attribute', 'country=越南'), ('country_mode', 'all')]
        response = client.get('/library/', query_string=params)
        assert response.status_code == 200
        return BeautifulSoup(response.data, 'html.parser').select_one('td[data-inventory-column="field_country"]')

    country = cell()
    assert '成員包含 · 3 個直接成員' in country.get_text(' ', strip=True)
    assert [v.get_text() for v in country.select('[data-member-countries] span')] == ['越南 1／3', '馬來西亞 1／3']
    assert '國家未知 1／3' in country.get_text(' ', strip=True)
    assert '全體共同' not in country.get_text()
    assert cell('effective') is None
    assert cell('effective', False).get_text(strip=True) == '未知'
    # Common and own classification remain separate from the member distribution.
    for child in children:
        service.update(child, {'country': ['馬來西亞', '越南']})
    assert '全體共同' in cell().get_text()
    assert '越南 3／3' in cell().get_text()
    assert not cell('effective').select('[data-member-countries]')
    service.update(album, {'country': ['美國']})
    country = cell()
    assert '美國' in country.get_text() and '成員包含' in country.get_text()
    assert '全體共同' not in country.get_text()


@pytest.mark.parametrize('ui', ['baseline', 'workbench'])
@pytest.mark.parametrize('key,label,first,second,expected', [
    ('people', '人物', ['甲', '乙'], ['乙'], ['乙 2／4', '甲 1／4']),
    ('censorship', '有無碼', ['有碼'], ['無碼'], ['有碼 1／4', '無碼 1／4']),
])
def test_member_people_and_censorship_counts_unknown_common_and_overrides(
        classification_app, ui, key, label, first, second, expected):
    app, db, _ = classification_app
    with db.write_transaction() as conn:
        sync = CatalogSyncService(db)
        album = sync._upsert(conn, identity_key='distribution-album', source_kind='eagle',
            source_key='distribution-album', item_type='album', title='成員分布測試')
        children = [sync._upsert(conn, identity_key=f'distribution-{i}', source_kind='eagle',
            source_key=f'distribution-{i}', item_type='image', title=f'成員分布 {i}') for i in range(4)]
        conn.execute(text('INSERT INTO catalog_album_members VALUES(:a,:m)'),
                     [{'a': album, 'm': child} for child in children])
    service = ClassificationService(db)
    service.update(children[0], {key: first})
    service.update(children[1], {key: second})
    service.update(children[2], {key: ['未知'] if key == 'censorship' else []})
    client = app.test_client()

    def cell(scope='members'):
        response = client.get('/library/', query_string={'q': '成員分布測試', 'type': 'album',
                                                        'attribute_scope': scope, 'ui': ui})
        assert response.status_code == 200
        return BeautifulSoup(response.data, 'html.parser').select_one(f'td[data-inventory-column="field_{key}"]')

    result = cell()
    assert [v.get_text() for v in result.select('[data-member-classifications] span')] == expected
    assert label + '未知 2／4' in result.get_text(' ', strip=True)
    assert '全體共同' not in result.get_text()
    assert not cell('effective').select('[data-member-classifications]')
    for child in children:
        service.update(child, {key: first})
    assert '全體共同' in cell().get_text()
    assert first[0] + ' 4／4' in cell().get_text()
    service.update(album, {key: second})
    assert '全體共同' not in cell().get_text()
    assert '成員包含' in cell().get_text()
    for child in children:
        service.update(child, {key: []})
    assert label + '未知 4／4' in cell().get_text(' ', strip=True)
    assert not cell().select('[data-member-classifications] span')


def test_country_filter_api_and_server_rendering(classification_app):
    app, db, _ = classification_app
    seed_country_filters(db)
    client = app.test_client()
    for mode, total in [('any', 3), ('all', 1)]:
        params = [('source', 'local'), ('attribute', 'country=日本'), ('attribute', 'country=台灣'), ('country_mode', mode)]
        assert client.get('/api/catalog/items', query_string=params).json['total_estimate'] == total
        response = client.get('/library/', query_string=params)
        page = BeautifulSoup(response.data, 'html.parser')
        assert len(page.select('[data-inventory-item]')) == total
        assert [v['value'] for v in page.select('[data-country-filter] input:checked')] == ['country=台灣', 'country=日本']
        assert page.select_one('[name="country_mode"] option[selected]')['value'] == mode
        sort_link = page.select_one('[data-inventory-column="title"] a')['href']
        assert 'country_mode=' + mode in sort_link
        assert sort_link.count('attribute=') == 2
    assert client.get('/api/catalog/items?country_mode=bad').status_code == 400
    # Several countries plus the other fields must not hit the old 20-input cap;
    # unselected native selects submit empty values as well.
    many = [('attribute', f'country=地區{i}') for i in range(22)] + [('attribute', '')] * 5
    assert client.get('/api/catalog/items', query_string=[*many, ('country_mode', 'any')]).status_code == 200
    assert client.get('/api/catalog/items', query_string=[('attribute', f'country=地區{i}') for i in range(41)]).status_code == 400
    # Unknown / removed choices remain visible so a bookmarked filter is removable.
    page = BeautifulSoup(client.get('/library/?attribute=country%3D不存在').data, 'html.parser')
    assert page.select_one('[data-country-filter] input:checked')['value'] == 'country=不存在'


@pytest.mark.parametrize('width', [1280, 1440])
@pytest.mark.parametrize('ui', ['baseline', 'workbench'])
def test_country_multiselect_desktop_inventory_and_navigator(classification_app, width, ui):
    from threading import Thread
    from werkzeug.serving import make_server
    from urllib.parse import parse_qs, urlsplit
    playwright = pytest.importorskip('playwright.sync_api')
    app, db, _ = classification_app
    seed_country_filters(db)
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
            for path, count_selector, apply_name in [('/library/', '[data-inventory-item]', '套用'),
                    ('/navigator/?source=local&mode=general', '[data-navigator-item]', '套用篩選')]:
                live = path.startswith('/navigator/')
                page.goto(base + path + ('&' if '?' in path else '?') + 'ui=' + ui, wait_until='networkidle')
                if live:
                    page.locator('.navigator-advanced > summary').click()
                    panel = page.locator('.catalog-filter-panel')
                    assert panel.bounding_box()['width'] <= 420
                    assert panel.evaluate('(el) => el.scrollWidth <= el.clientWidth')
                    assert not panel.get_by_role('button', name=apply_name, exact=True).count()
                    footer = panel.locator('.navigator-query-actions')
                    panel.locator('.filter-section > summary').press('Enter')
                    page.locator('#navigator-duration-max').wait_for(state='visible')
                    bottom = footer.bounding_box()['y']
                    assert bottom + footer.bounding_box()['height'] <= 900
                    panel.locator('.navigator-explore > summary').scroll_into_view_if_needed()
                    assert footer.bounding_box()['y'] == bottom
                    duration = panel.locator('#navigator-duration-max')
                    duration.fill('20')
                    panel.locator('#navigator-duration-min').fill('40')
                    playwright.expect(footer).to_contain_text('最短秒數不能大於最長秒數')
                    assert 'duration_max' not in parse_qs(urlsplit(page.url).query)
                    duration.fill('60')
                    page.wait_for_url(lambda url: parse_qs(urlsplit(url).query).get('duration_max') == ['60'])
                    playwright.expect(duration).to_be_focused()
                    panel.locator('#navigator-duration-min').fill('')
                    duration.fill('')
                    page.wait_for_url(lambda url: 'duration_max' not in parse_qs(urlsplit(url).query))
                    playwright.expect(duration).to_be_focused()
                    panel.locator('.filter-section > summary').click()
                picker = page.locator('[data-country-filter]')
                summary = picker.locator('summary')
                container = page.locator('.catalog-filter-panel' if path.startswith('/navigator/') else '#inventory-query')
                container_height = container.bounding_box()['height']
                summary.click()
                assert container.bounding_box()['height'] <= container_height + 1
                picker.get_by_role('checkbox', name='日本', exact=True).check()
                picker.get_by_role('checkbox', name='台灣', exact=True).check()
                if live:
                    playwright.expect(page.locator(count_selector)).to_have_count(3)
                    playwright.expect(picker.locator('details[open]')).to_be_visible()
                    playwright.expect(picker.get_by_role('checkbox', name='台灣', exact=True)).to_be_focused()
                assert '日本' in summary.inner_text() and '台灣' in summary.inner_text()
                assert picker.locator('[name="country_mode"]').input_value() == 'any'
                panel = picker.locator('.country-filter-panel').bounding_box()
                assert panel['x'] >= 0 and panel['x'] + panel['width'] <= width
                page.keyboard.press('Escape')
                assert not picker.locator('details').evaluate('(e) => e.open')
                assert summary.evaluate('(e) => e === document.activeElement')
                if live:
                    assert page.locator('.navigator-advanced').evaluate('(e) => e.open')
                if not live:
                    page.get_by_role('button', name=apply_name, exact=True).click()
                    page.wait_for_load_state('networkidle')
                assert page.locator(count_selector).count() == 3
                params = parse_qs(urlsplit(page.url).query)
                assert set(params['attribute']) == {'country=日本', 'country=台灣'}
                assert params['country_mode'] == ['any']
                page.reload(wait_until='networkidle')
                if live:
                    page.locator('.navigator-advanced > summary').click()
                summary.click()
                assert picker.locator('input:checked').count() == 2
                picker.get_by_role('combobox', name='國家篩選規則').select_option('all')
                if not live:
                    page.get_by_role('button', name=apply_name, exact=True).click()
                    page.wait_for_load_state('networkidle')
                playwright.expect(page.locator(count_selector)).to_have_count(1)
                if not live:
                    summary.click()
                picker.get_by_role('button', name='清空選擇').click()
                assert picker.locator('input:checked').count() == 0
                playwright.expect(summary).to_contain_text('不限')
                if not live:
                    page.get_by_role('button', name=apply_name, exact=True).click()
                    page.wait_for_load_state('networkidle')
                playwright.expect(page.locator(count_selector)).to_have_count(4)
                if live:
                    playwright.expect(picker.locator('details[open]')).to_be_visible()
                    page.keyboard.press('Escape')
                    tags = page.locator('#navigator-tags')
                    tags.fill('synthetic-no-match')
                    playwright.expect(page.locator(count_selector)).to_have_count(0)
                    playwright.expect(tags).to_be_focused()
                    tags.fill('')
                    playwright.expect(page.locator(count_selector)).to_have_count(4)
                    playwright.expect(tags).to_be_focused()
                    favorite = page.locator('.filter-toggle input[name=favorite]')
                    favorite.check()
                    page.wait_for_url(lambda url: parse_qs(urlsplit(url).query).get('favorite') == ['1'])
                    playwright.expect(favorite).to_be_checked()
                    playwright.expect(page.locator(count_selector)).to_have_count(0)
                    page.locator('.navigator-query-actions a').click()
                    playwright.expect(page.locator(count_selector)).to_have_count(4)
                    playwright.expect(favorite).to_be_visible()
                    playwright.expect(favorite).not_to_be_checked()
                    playwright.expect(page.locator('.filter-feedback')).to_have_text('4 個項目')
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                page.screenshot(path=f'/tmp/flowinone-country-{ui}-{width}-' + ('navigator' if live else 'inventory') + '.png')
                if live:
                    page.keyboard.press('Escape')
                    playwright.expect(page.locator('.catalog-filter-panel')).to_be_hidden()
            assert not errors
            browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=3)
