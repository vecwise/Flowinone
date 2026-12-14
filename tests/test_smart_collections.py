"""Custom rules remain live, bounded by modes/sources and the Catalog contract."""
import json
import os
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup
import pytest
from sqlalchemy import text

from run import create_app
from src.flowinone.catalog.browse import CatalogService
from src.flowinone.catalog.classification import ClassificationService
from src.flowinone.catalog.query import CatalogQuery
from src.flowinone.catalog.smart_collections import SmartCollectionService, empty_rules
from src.flowinone.catalog.sync import CatalogSyncService
from src.flowinone.resource_library.database import get_resource_database


@pytest.fixture
def library(tmp_path, monkeypatch):
    monkeypatch.setattr('src.flowinone.web.common.compute_feature_flags', lambda: {'eagle': False, 'chrome': False, 'db': False})
    monkeypatch.setattr('src.flowinone.catalog.blueprint.is_eagle_available', lambda: True)
    monkeypatch.setattr('src.flowinone.config.DB_route_external', str(tmp_path))
    app = create_app({'TESTING': True, 'FLOWINONE_CATALOG_SYNC_INLINE': False,
                      'FLOWINONE_RESOURCE_DB_PATH': str(tmp_path / 'smart.db'),
                      'FLOWINONE_RESOURCE_LINK_THUMBNAILS': False})
    db = get_resource_database(tmp_path / 'smart.db', migrate=True)
    ids = {}
    with db.write_transaction() as conn:
        for key, source, title, tags, folder, path in [
            ('text', 'local', '開始水彩閱讀', [], '', 'Books/topic.pdf'),
            ('tag', 'resources', 'Practice reference', ['watercolors'], '', ''),
            ('folder', 'bookmarks', 'Practice notes', [], 'Learning / Sketch / Notes', ''),
            ('local-folder', 'local', 'Quiet practice', [], '', 'sketch/session/one.mp4'),
            ('h', 'eagle', '水彩 H', ['h'], '', ''),
            ('music', 'eagle', '寫生 music', ['music'], '', ''),
            ('other', 'resources', 'Resume unrelated', [], '', ''),
        ]:
            ids[key] = CatalogSyncService(db)._upsert(conn, identity_key=key, source_kind=source, source_key=key,
                title=title, item_type='web_page', tags=[(tag, source) for tag in tags], source_path=path,
                original_url='https://example.test/' + key, detail_uri='https://example.test/' + key,
                thumbnail_ref='/static/collection_non_h.svg', metadata={'folder_path':folder})
    return app, app.test_client(), db, ids


def watercolor_rules():
    return {**empty_rules(), 'keywords': ['水彩','調色','寫生','watercolor','watercolors'],
            'tags': ['watercolors'], 'folders':['bookmarks_folder:Learning / Sketch', 'local_folder:external:sketch']}


def page(client, url):
    response = client.get(url, follow_redirects=True)
    assert response.status_code == 200
    return BeautifulSoup(response.data, 'html.parser')


def form_payload(soup):
    form = soup.select_one('.smart-collection-form')
    values = {}
    for node in form.select('input, textarea, select'):
        name = node.get('name')
        if not name or node.get('type') == 'checkbox' and not node.has_attr('checked'):
            continue
        if node.name == 'select':
            selected = node.select('option[selected]')
            if node.has_attr('multiple'):
                values[name] = [option['value'] for option in selected]
            else:
                values[name] = (selected or node.select('option'))[0]['value']
        else:
            value = node.text if node.name == 'textarea' else node.get('value', 'on')
            if name in {'sources','attribute'}:
                values.setdefault(name, []).append(value)
            else:
                values[name] = value
    return values


def test_union_membership_sources_modes_paging_and_live_updates(library):
    _app, client, db, ids = library
    smart, catalog = SmartCollectionService(db), CatalogService(db)
    entry = smart.save('水彩', 'non-h', '閱讀與練習', watercolor_rules())
    query = CatalogQuery.create(mode='non-h', target='collection:' + entry.key, sort='title', limit=2)
    expected = {ids[key] for key in ('text','tag','folder','local-folder')}
    found = []
    while True:
        result = catalog.list(query)
        assert result['total_estimate'] == 4
        found.extend(item['id'] for item in result['items'])
        if not result['next_cursor']:
            break
        query = CatalogQuery.create(**{**query.public_dict(), 'cursor': result['next_cursor']})
    assert set(found) == expected and len(found) == 4
    assert catalog.matching_ids(CatalogQuery.create(target='collection:' + entry.key), list(ids.values())) == expected
    related = client.get(f'/api/catalog/items/{ids["tag"]}/related', query_string={'target':'collection:'+entry.key}).json['items']
    assert {item['id'] for item in related} <= expected
    assert catalog.list(CatalogQuery.create(target='collection:' + entry.key, mode='h'))['items'] == []
    client.set_cookie('flowinone_browse_sources', 'bookmarks')
    home = page(client, '/home/')
    card = home.select_one(f'[data-collection="{entry.key}"]')
    assert '1 筆網頁／其他' in card.text and card.select_one('img')['src'] in {'/static/collection_non_h.svg'}
    client.delete_cookie('flowinone_browse_sources')
    with db.write_transaction() as conn:
        new = CatalogSyncService(db)._upsert(conn, identity_key='new', source_kind='resources', source_key='new',
            item_type='web_page', title='每天調色的練習', original_url='https://example.test/new')
    CatalogService.mark_browse_data_changed(db)
    assert catalog.list(CatalogQuery.create(target='collection:' + entry.key))['total_estimate'] == 5
    # Editing the stored rules invalidates already-cached counts for this same target.
    smart.save(entry.label, entry.mode, entry.description, {**empty_rules(), 'tags':['watercolors']}, key=entry.key)
    assert [item['id'] for item in catalog.list(CatalogQuery.create(target='collection:' + entry.key))['items']] == [ids['tag']]
    assert SmartCollectionService(db).get(entry.key).rules['tags'] == ['watercolors']


def test_intersection_and_captured_filters_share_catalog_semantics(library):
    _app, _client, db, ids = library
    smart, catalog = SmartCollectionService(db), CatalogService(db)
    ClassificationService(db).update(ids['tag'], {}, tags=['practice'])
    rules = {**empty_rules(), 'keywords':['Practice'], 'tags':['watercolors','practice'], 'tag_mode':'all', 'match':'all'}
    entry = smart.save('交集', 'non-h', '', rules)
    assert [item['id'] for item in catalog.list(CatalogQuery.create(target='collection:' + entry.key))['items']] == [ids['tag']]
    query = CatalogQuery.create(q='Practice', sources=['resources'], media='page', favorite=True, sort='random', seed=55, cursor='stale')
    captured = smart.from_query(query)
    assert not {'cursor','sort','seed','mode','target'} & captured['filters'].keys()
    saved = smart.save('篩選', 'non-h', '', captured)
    assert catalog.list(CatalogQuery.create(target='collection:' + saved.key))['items'] == []
    catalog.record_event(ids['tag'], 'favorite', value=True)
    assert [item['id'] for item in catalog.list(CatalogQuery.create(target='collection:' + saved.key))['items']] == [ids['tag']]
    # Membership requires both the saved source restriction and current sources.
    assert catalog.list(CatalogQuery.create(target='collection:' + saved.key, sources=['local']))['items'] == []
    with db.engine.connect() as conn:
        tag_id = conn.execute(text("SELECT id FROM catalog_tags WHERE normalized_name='watercolors'")).scalar()
    tagged = CatalogQuery.create(target='tag:' + tag_id, tags=['practice','other'], tag_mode='any')
    scoped = smart.save('帶入範圍', 'non-h', '', smart.from_query(tagged))
    assert {item['id'] for item in catalog.list(CatalogQuery.create(target='collection:' + scoped.key))['items']} == {ids['tag']}


def test_validation_cannot_make_nested_or_unsafe_sets(library):
    _app, _client, db, _ids = library
    smart = SmartCollectionService(db)
    for rules in [empty_rules(), {**empty_rules(), 'keywords':['***']},
                  {**empty_rules(), 'folders':['collection:career']},
                  {**empty_rules(), 'folders':['local_folder:external:../outside']},
                  {**empty_rules(), 'keywords':['水彩'], 'filters':{'target':'collection:career'}},
                  {**empty_rules(), 'keywords':['水彩'], 'filters':{'sources':[]}},
                  {**empty_rules(), 'keywords':['水彩'], 'filters':{'duration_min':float('nan')}}]:
        with pytest.raises(ValueError):
            smart.save('Invalid', 'non-h', '', rules)
    entry = smart.save('<script>literal</script>', 'non-h', '', {**empty_rules(), 'tags':["x'); DROP TABLE catalog_items; --"]})
    assert CatalogService(db).list(CatalogQuery.create(target='collection:' + entry.key))['total_estimate'] == 0
    assert CatalogService(db).count() == 7
    with pytest.raises(ValueError, match='同名'):
        smart.save(entry.label, 'non-h', '', {**empty_rules(), 'keywords':['水彩']})


def test_eagle_folder_rules_fail_closed_after_library_switch_and_state_changes(library, monkeypatch):
    _app, _client, db, _ids = library
    signature = 'a' * 64
    folders = {'root':{'name':'水彩','parent_id':None}, 'child':{'name':'Practice','parent_id':'root'}}
    monkeypatch.setattr('src.flowinone.catalog.folders.get_eagle_catalog_folders', lambda **kwargs:(signature,folders))
    with db.write_transaction() as conn:
        conn.execute(text("INSERT INTO catalog_sync_state(source_kind,source_signature,status,item_count,synced_at) VALUES('eagle',:sig,'complete',1,'now')"), {'sig':signature})
        item = CatalogSyncService(db)._upsert(conn, identity_key='nested', source_kind='eagle', source_key='nested',
            item_type='image',title='Nested practice',metadata={'folders':['child']})
    entry = SmartCollectionService(db).save('資料夾', 'non-h', '',
        {**empty_rules(),'folders':['eagle_tree:'+signature+':root']})
    query, catalog = CatalogQuery.create(target='collection:'+entry.key), CatalogService(db)
    assert [row['id'] for row in catalog.list(query)['items']] == [item]
    catalog.record_event(item,'hide')
    assert catalog.list(query)['items'] == []
    catalog.record_event(item,'unhide')
    assert catalog.list(query)['total_estimate'] == 1
    with db.write_transaction() as conn:
        conn.execute(text("UPDATE catalog_sync_state SET source_signature=:sig WHERE source_kind='eagle'"), {'sig':'b'*64})
    CatalogService.mark_browse_data_changed(db)
    assert catalog.list(query)['items'] == []


@pytest.mark.parametrize('keywords', [['水彩','Practice'], ['Practice notes','寫生'], ['水彩 Practice']])
def test_combined_keyword_query_matches_individual_collection_searches(library, keywords):
    _app, _client, db, _ids = library
    catalog = CatalogService(db)
    expected = set()
    with db.engine.connect() as conn:
        for keyword in keywords:
            sql, params = catalog.membership_query(CatalogQuery.create(q=keyword), topic_search=True)
            expected.update(conn.execute(text(sql), params).scalars())
        sql, params = catalog.keyword_membership_query(keywords)
        assert set(conn.execute(text(sql), params).scalars()) == expected


def test_editor_preview_errors_capture_persistence_and_delete(library):
    app, client, db, ids = library
    editor = page(client, '/library/collections/new/')
    data = form_payload(editor)
    data.update(label='水彩', keywords='水彩\n調色', action='preview')
    assert client.post('/library/collections/new/', data={**data,'csrf_token':''}).status_code == 403
    preview = client.post('/library/collections/new/', data=data)
    assert preview.status_code == 200 and '1 個符合項目' in BeautifulSoup(preview.data,'html.parser').select_one('[data-collection-preview]').text
    assert SmartCollectionService(db).list() == []
    invalid = client.post('/library/collections/new/', data={**data,'duration_min':'-2'})
    assert invalid.status_code == 400
    assert BeautifulSoup(invalid.data,'html.parser').select_one('#collection-label')['value'] == '水彩'
    saved = client.post('/library/collections/new/', data={**data,'action':'save'})
    assert saved.status_code == 302
    entry = SmartCollectionService(db).list()[0]
    assert entry.label == '水彩'
    assert page(client, '/library/collections/').select_one('[data-custom-collection]')['data-custom-collection'] == entry.key
    persisted = create_app({'TESTING':True, 'FLOWINONE_RESOURCE_DB_PATH':str(db.path), 'FLOWINONE_CATALOG_SYNC_INLINE':False})
    assert page(persisted.test_client(), '/home/').select_one(f'[data-collection="{entry.key}"]')
    capture = page(client, '/library/collections/new/?capture=1&q=Practice&source=resources&favorite=1&media=page')
    fields = form_payload(capture)
    assert fields['keywords'] == 'Practice' and fields['sources'] == ['resources'] and fields['favorite'] == 'on'
    assert '不支援巢狀' in client.get('/library/collections/new/?capture=1&target=collection:career').get_data(as_text=True)
    assert client.get('/library/collections/' + entry.key + '/delete/').status_code == 405
    before = CatalogService(db).count()
    assert client.post('/library/collections/' + entry.key + '/delete/', data={'csrf_token':data['csrf_token']}).status_code == 302
    assert CatalogService(db).count() == before
    assert client.get('/collections/' + entry.key + '/').status_code == 404


@pytest.mark.parametrize('width', [1280,1440])
@pytest.mark.parametrize('ui', ['baseline','workbench'])
def test_desktop_watercolor_collection_create_browse_edit_and_remove(library, width, ui):
    from threading import Thread
    from werkzeug.serving import make_server
    playwright = pytest.importorskip('playwright.sync_api')
    app, _client, db, ids = library
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    capture = Path(os.environ['FLOWINONE_REVIEW_DIR']) if os.environ.get('FLOWINONE_REVIEW_DIR') else None
    if capture:
        capture.mkdir(parents=True, exist_ok=True)
    try:
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(channel='chrome', headless=True)
            page = browser.new_page(viewport={'width':width,'height':900})
            errors=[]
            page.on('pageerror', lambda error: errors.append(str(error)))
            base=f'http://127.0.0.1:{server.server_port}'
            page.goto(base+'/home/non-h/?ui='+ui, wait_until='networkidle')
            page.get_by_role('link', name='建立 Collection', exact=True).click()
            page.locator('#collection-label').fill('水彩')
            page.locator('#collection-description').fill('閱讀、調色與寫生練習')
            page.locator('#collection-keywords').fill('水彩\n調色\n寫生\nwatercolor\nwatercolors')
            page.locator('#collection-tags').fill('watercolors')
            page.locator('#collection-folder-filter').fill('Sketch')
            page.locator('#collection-folders').select_option('bookmarks_folder:Learning / Sketch')
            page.get_by_role('button', name='預覽符合數量', exact=True).click()
            page.wait_for_load_state('networkidle')
            assert '3 個符合項目' in page.locator('[data-collection-preview]').inner_text()
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            page.evaluate('window.scrollTo(0,0)')
            if capture:
                page.screenshot(path=str(capture/f'editor-{ui}-{width}.png'), full_page=True)
            original_keywords = page.locator('#collection-keywords').input_value()
            page.locator('#collection-keywords').fill('\n'.join('term'+str(number) for number in range(13)))
            page.get_by_role('button', name='預覽符合數量', exact=True).click()
            page.wait_for_load_state('networkidle')
            assert page.get_by_role('alert').filter(has_text='最多 12 筆').is_visible()
            page.evaluate('window.scrollTo(0,0)')
            if capture:
                page.screenshot(path=str(capture/f'error-{ui}-{width}.png'), full_page=True)
            page.locator('#collection-keywords').fill(original_keywords)
            page.get_by_role('button', name='儲存 Collection', exact=True).click()
            page.wait_for_load_state('networkidle')
            assert page.get_by_role('status').filter(has_text='已儲存到 non-H 首頁').is_visible()
            entry=SmartCollectionService(db).list()[0]
            page.goto(base+'/library/collections/?ui='+ui, wait_until='networkidle')
            if capture:
                page.screenshot(path=str(capture/f'list-{ui}-{width}.png'), full_page=True)
            page.get_by_role('link', name='編輯 水彩', exact=True).click()
            page.get_by_role('link', name='查看對應首頁', exact=True).click()
            page.wait_for_load_state('networkidle')
            assert page.locator(f'[data-collection="{entry.key}"]').is_visible()
            if capture:
                page.screenshot(path=str(capture/f'home-{ui}-{width}.png'), full_page=True)
            page.locator(f'[data-collection="{entry.key}"]').click()
            page.wait_for_load_state('networkidle')
            assert page.locator('[data-navigator-item]').count() == 3
            page.locator('#navigator-q').fill('Practice')
            page.locator('#navigator-q').press('Enter')
            page.wait_for_load_state('networkidle')
            assert page.locator('[data-navigator-item]').count() == 2
            page.locator('[data-navigator-item]').first.hover()
            page.locator('[data-gallery-detail-open]').first.click()
            page.locator('[data-gallery-detail-content]:not([hidden])').wait_for()
            page.keyboard.press('Escape')
            assert page.locator('#navigator-q').input_value() == 'Practice'
            if capture:
                page.screenshot(path=str(capture/f'browse-{ui}-{width}.png'), full_page=True)
            page.get_by_text('收錄規則', exact=True).click()
            page.get_by_role('link', name='查看與編輯集合條件', exact=True).click()
            page.locator('#collection-mode').select_option('music')
            page.get_by_role('button', name='儲存 Collection', exact=True).click()
            page.wait_for_load_state('networkidle')
            page.goto(base+'/home/non-h/?ui='+ui, wait_until='networkidle')
            assert page.locator(f'[data-collection="{entry.key}"]').count() == 0
            page.goto(base+'/home/music/?ui='+ui, wait_until='networkidle')
            assert '1 筆網頁／其他' in page.locator(f'[data-collection="{entry.key}"]').inner_text()
            page.goto(base+'/library/collections/'+entry.key+'/edit/?ui='+ui, wait_until='networkidle')
            page.get_by_text('移除這個 Collection', exact=True).click()
            page.get_by_role('button', name='確認移除 水彩', exact=True).click()
            page.wait_for_load_state('networkidle')
            assert page.locator('[data-custom-collection]').count() == 0
            assert CatalogService(db).count() == 7
            assert not errors
            browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=3)


@pytest.mark.parametrize('ui,width', [('baseline',1280), ('baseline',1440), ('workbench',1280), ('workbench',1440)])
@pytest.mark.parametrize('action', ['preview','save','delete'])
def test_slow_smart_collection_form_submits_once_and_preserves_action(library, ui, width, action):
    from threading import Thread
    from werkzeug.serving import make_server
    playwright = pytest.importorskip('playwright.sync_api')
    app, _client, db, _ids = library
    smart = SmartCollectionService(db)
    entry = smart.save('慢回應驗收', 'non-h', '', {**empty_rules(), 'keywords':['Practice']}) if action == 'delete' else None
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(channel='chrome', headless=True)
            page = browser.new_page(viewport={'width':width, 'height':900})
            path = f'/library/collections/{entry.key}/edit/' if entry else '/library/collections/new/'
            page.goto(f'http://127.0.0.1:{server.server_port}{path}?ui={ui}', wait_until='networkidle')
            if action == 'delete':
                page.get_by_text('移除這個 Collection', exact=True).click()
                button = page.get_by_role('button', name='確認移除 慢回應驗收', exact=True)
            else:
                page.locator('#collection-label').fill('慢回應驗收')
                page.locator('#collection-keywords').fill('Practice')
                button = page.get_by_role('button', name='預覽符合數量' if action == 'preview' else '儲存 Collection', exact=True)
            pending = []

            def hold(route):
                if route.request.method == 'POST':
                    record = [route, None]
                    pending.append(record)
                    record[1] = route.fetch(max_redirects=0)
                else:
                    route.continue_()

            page.route('**/library/collections/**', hold)
            button.evaluate('(n)=>n.scrollIntoView({block:"center",behavior:"instant"})')
            box = button.bounding_box()
            x, y = box['x'] + box['width']/2, box['y'] + box['height']/2
            page.mouse.click(x,y)
            page.wait_for_timeout(200)
            page.mouse.click(x,y)
            page.wait_for_timeout(200)
            assert len(pending) == 1
            payload = parse_qs(pending[0][0].request.post_data)
            if action != 'delete':
                assert payload['action'] == [action]
            with page.expect_navigation(wait_until='networkidle'):
                pending[0][0].fulfill(response=pending[0][1])
            assert page.locator('html').get_attribute('data-ui') == ui
            assert len(smart.list()) == (1 if action == 'save' else 0)
            assert page.locator('[data-collection-preview]' if action == 'preview' else '.resource-alert.is-success').is_visible()
            page.go_back(wait_until='networkidle')
            assert page.locator('button[type=submit]:disabled').count() == 0
            browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=3)


@pytest.mark.parametrize('field,value,clear', [('target','not-a-target','clear_captured_range'),
                                             ('attribute','not-an-attribute','clear_attributes')])
@pytest.mark.parametrize('action', ['preview','save'])
def test_invalid_captured_filter_can_be_removed_without_losing_form(library, field, value, clear, action):
    _app, client, db, _ids = library
    data = form_payload(page(client, '/library/collections/new/'))
    data.update(label='修正帶入條件', keywords='Practice', action=action)
    data[field] = value
    response = client.post('/library/collections/new/?ui=workbench', data=data)
    assert response.status_code == 400
    error = BeautifulSoup(response.data, 'html.parser')
    assert error.select_one('[role=alert]')
    assert error.select_one('#collection-label')['value'] == '修正帶入條件'
    assert error.select_one(f'input[name="{field}"]')['value'] == value
    assert error.select_one('.smart-extra-filters[open]')
    assert SmartCollectionService(db).list() == []
    retry = form_payload(error)
    retry.update(action='preview', **{clear:'1'})
    result = client.post('/library/collections/new/?ui=workbench', data=retry)
    assert result.status_code == 200
    assert BeautifulSoup(result.data, 'html.parser').select_one('[data-collection-preview]')


@pytest.mark.parametrize('action', ['preview','save'])
def test_native_form_with_all_sources_still_requires_a_real_condition(library, action):
    _app, client, db, _ids = library
    data = form_payload(page(client, '/library/collections/new/'))
    data.update(label='沒有條件', action=action)
    # The rendered source checkboxes have a different order from CATALOG_SOURCES.
    response = client.post('/library/collections/new/', data=data)
    assert response.status_code == 400
    assert '至少填一個搜尋條件' in response.get_data(as_text=True)
    assert SmartCollectionService(db).list() == []
    data['sources'] = ['local']
    preview = client.post('/library/collections/new/', data={**data, 'action':'preview'})
    assert preview.status_code == 200


def test_saved_search_capture_shares_filters_without_losing_browse_options(library):
    _app, _client, db, ids = library
    catalog, smart = CatalogService(db), SmartCollectionService(db)
    ClassificationService(db).update(ids['tag'], {
        'browse_mode': ['non-H'], 'country': ['日本'], 'censorship': ['無碼'],
    })
    catalog.record_event(ids['tag'], 'favorite')
    query = CatalogQuery.create(q='Practice', sources=['resources'], tags=['watercolors'],
        attribute=['country=日本', 'censorship=無碼'], attribute_scope='effective',
        favorite=True, unviewed=True, mode='non-h', media='page',
        sort='random', seed=123, reverse=True, limit=1, cursor='discard')
    saved = catalog.save_search('常用條件', query.public_dict(), pinned=False)
    restored = CatalogQuery.create(**saved['query'])
    captured = smart.from_query(restored)
    assert captured['filters'] == restored.filter_dict(exclude={'q', 'tags', 'tag_mode'})
    collection = smart.save('同一組篩選', restored.mode, '', captured)
    direct = catalog.list(restored)
    grouped = catalog.list(CatalogQuery.create(target='collection:' + collection.key, mode=restored.mode))
    assert {item['id'] for item in direct['items']} == {item['id'] for item in grouped['items']} == {ids['tag']}
    assert restored.cursor == '' and saved['pinned'] is False
    assert (restored.sort, restored.seed, restored.reverse, restored.limit) == ('random', 123, True, 1)
    assert not {'mode', 'channel', 'album_reading', 'sort', 'seed', 'reverse', 'limit', 'cursor'} & captured['filters'].keys()
    # Membership changes are visible through both entrances without resaving.
    catalog.record_event(ids['tag'], 'view')
    assert catalog.list(restored)['items'] == []
    assert catalog.list(CatalogQuery.create(target='collection:' + collection.key))['items'] == []


def test_existing_saved_queries_and_collection_rows_survive_reads_and_updates(library):
    _app, _client, db, _ids = library
    catalog, smart = CatalogService(db), SmartCollectionService(db)
    collection = smart.save('既有集合', 'non-h', '保留說明', watercolor_rules())
    # Legacy saved searches accept Collection targets and tolerant old values;
    # Collection editing retains its stricter no-recursion/finite-range rules.
    legacy = {'q': 'Practice', 'target': 'collection:' + collection.key, 'sources': ['resources'],
              'sort': 'newest', 'duration_min': -1, 'added_from': 'old date'}
    with db.write_transaction() as conn:
        conn.execute(text('''INSERT INTO saved_catalog_searches
            (id,label,query_json,query_signature,is_pinned,created_at,updated_at,last_used_at)
            VALUES('legacy','舊常用條件',:query,'old-signature',0,'created','updated','last-used')'''),
            {'query': json.dumps(legacy, ensure_ascii=False)})
    tables = ('saved_catalog_searches', 'smart_collections')
    with db.engine.connect() as conn:
        before = {table: conn.execute(text(f'SELECT * FROM {table} ORDER BY id')).all() for table in tables}
    saved = CatalogService(db).get_saved_search('legacy')
    assert saved['query']['target'] == 'collection:' + collection.key
    assert saved['query']['duration_min'] == -1 and saved['query']['added_from'] == 'old date'
    assert saved['query']['sort'] == 'recently_added'
    CatalogService(db).list_saved_searches()
    assert SmartCollectionService(db).get(collection.key).rules == collection.rules
    SmartCollectionService(db).list()
    with db.engine.connect() as conn:
        for table in tables:
            assert conn.execute(text(f'SELECT * FROM {table} ORDER BY id')).all() == before[table]
    updated = catalog.save_search('改名並置頂', saved['query'], saved_search_id='legacy', pinned=True)
    assert updated['created_at'] == 'created' and updated['last_used_at'] == 'last-used'
    assert updated['pinned'] and updated['label'] == '改名並置頂'
    with pytest.raises(ValueError, match='不支援巢狀'):
        smart.from_query(CatalogQuery.create(**updated['query']))
    assert smart.get(collection.key).rules == collection.rules
