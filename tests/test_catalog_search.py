"""Keyword matching shared by Catalog, saved views, and Smart Collections."""
import json
from threading import Thread
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup
import pytest
from sqlalchemy import text

from run import create_app
from src.flowinone.catalog.aliases import AliasService
from src.flowinone.catalog.artifacts import PersonService
from src.flowinone.catalog.browse import CatalogService
from src.flowinone.catalog.classification import ClassificationService, import_metadata
from src.flowinone.catalog.query import CatalogQuery
from src.flowinone.catalog.smart_collections import SmartCollectionService, empty_rules
from src.flowinone.catalog.sync import CatalogSyncService
from src.flowinone.resource_library.database import get_resource_database


SEARCH = 'night　portrait Japan "Alex Lee"'
QUALIFIED_SEARCH = 'night　tag:Portraiture country:日本 person:"A. Lee"'


@pytest.fixture
def search_library(tmp_path, monkeypatch, automatic_local):
    monkeypatch.setattr('src.flowinone.web.common.compute_feature_flags', lambda: {})
    monkeypatch.setattr('src.flowinone.catalog.blueprint.is_eagle_available', lambda: False)
    path = tmp_path / 'search.sqlite'
    app = create_app({
        'TESTING': True, 'FLOWINONE_RESOURCE_DB_PATH': str(path),
        'FLOWINONE_CATALOG_SYNC_INLINE': False, 'FLOWINONE_RESOURCE_LINK_THUMBNAILS': False,
    })
    db = get_resource_database(path)
    sync = CatalogSyncService(db)
    ids = {}
    with db.write_transaction() as conn:
        for key, source, title, tags, description in [
            ('local', 'local', 'Night Walk', ['Portrait', 'street photo'], ''),
            ('resource', 'resources', 'Night Market', ['Portrait'], ''),
            ('split', 'local', 'Night Ride', ['Portrait', 'street', 'photo'], ''),
            ('foreign', 'local', 'Night View', ['Portrait'], ''),
            ('missing_tag', 'local', 'Night Scene', [], ''),
            ('phrase_split', 'local', 'Street', [], 'Photo'),
            ('chinese', 'local', '城市街拍日記', [], '旅遊筆記'),
            ('alternate', 'local', 'Studio Session', [], ''),
        ]:
            ids[key] = sync._upsert(
                conn, identity_key=key, source_kind=source, source_key=key, item_type='image',
                title=title, description=description, tags=[(tag, source) for tag in tags],
                detail_uri=f'/items/{key}',
            )
        import_metadata(conn, ids['local'], source='import', description='人物：Alex Lee\n國家：日本')
    classification = ClassificationService(db)
    classification.update(ids['resource'], {'country': ['日本']})
    classification.update(ids['split'], {'country': ['日本'], 'people': ['Alex Kim', 'Sam Lee']})
    classification.update(ids['foreign'], {'country': ['Costa Rica'], 'people': ['Alex Lee']})
    classification.update(ids['missing_tag'], {'country': ['日本'], 'people': ['Alex Lee']})
    classification.update(ids['chinese'], {'country': ['日本']})
    people = PersonService(db)
    person = people.create('Alex Lee')
    people.link(person['id'], ids['resource'])
    aliases = AliasService(db)
    aliases.save('people', 'A. Lee', 'Alex Lee')
    aliases.save('tag', 'Portraiture', 'Portrait')
    return app, db, ids


def test_terms_match_across_fields_with_source_filters_and_paging(search_library):
    app, db, ids = search_library
    catalog = CatalogService(db)
    expected = {ids['local'], ids['resource']}
    query = CatalogQuery.create(q=SEARCH, limit=1)
    first = catalog.list(query, include_facets=False)
    second = catalog.list(CatalogQuery.create(q=SEARCH, limit=1, cursor=first['next_cursor']), include_facets=False)
    assert first['total_estimate'] == second['total_estimate'] == 2
    assert {first['items'][0]['id'], second['items'][0]['id']} == expected
    assert second['next_cursor'] is None
    assert catalog.matching_ids(CatalogQuery.create(q='night portraiture 日本 A. Lee'), list(ids.values())) == expected
    assert catalog.matching_ids(CatalogQuery.create(q='night portrait 日本 Alex Lee'),
                                list(ids.values())) == expected | {ids['split']}
    assert catalog.matching_ids(CatalogQuery.create(q='街拍 日本'), list(ids.values())) == {ids['chinese']}
    assert catalog.matching_ids(CatalogQuery.create(q='Night Rica'), list(ids.values())) == {ids['foreign']}
    result = app.test_client().get('/api/catalog/items', query_string={'q': SEARCH, 'source': 'local'}).json
    assert result['total_estimate'] == 1
    assert [item['id'] for item in result['items']] == [ids['local']]


@pytest.mark.parametrize('channel', ['', 'general', 'video', 'album'])
def test_empty_navigator_search_can_retry_in_another_mode(search_library, channel):
    app, db, _ids = search_library
    with db.write_transaction() as conn:
        match = CatalogSyncService(db)._upsert(
            conn, identity_key='trail-work', source_kind='local', source_key='trail-work',
            item_type='album' if channel == 'album' else 'video', title='古道紀錄', tags=[('Travel', 'local')],
            metadata={'browse_mode': 'nsfw'},
        )

    client = app.test_client()
    response = client.get('/navigator/', query_string={
        'mode': 'general', 'channel': channel, 'q': '古道', 'source': ['local', 'resources'],
        'attribute': ['', ''], 'tags': 'Travel', 'limit': 12,
    })
    page = BeautifulSoup(response.data, 'html.parser')
    assert not page.select('[data-navigator-item]')
    empty = page.select_one('.gallery-empty')
    assert 'General' in empty.get_text()
    links = {link.get_text(strip=True): link['href'] for link in empty.select('a')}
    assert '改用 music 搜尋' not in links
    retry = links['改用 NSFW 搜尋']
    args = parse_qs(urlsplit(retry).query)
    assert args['q'] == ['古道'] and args['mode'] == ['nsfw']
    assert args['source'] == ['local', 'resources'] and args['tags'] == ['travel'] and args['limit'] == ['12']
    assert args.get('channel', []) == ([channel] if channel in ('video', 'album') else [])
    result = BeautifulSoup(client.get(retry).data, 'html.parser')
    assert [item['data-navigator-item'] for item in result.select('[data-navigator-item]')] == [match]


def test_phrase_stays_within_one_value_and_metadata_respects_manual_overrides(search_library):
    _app, db, ids = search_library
    catalog = CatalogService(db)

    def matching(q):
        return {item['id'] for item in catalog.list(CatalogQuery.create(q=q), include_facets=False)['items']}

    assert matching('"street photo"') == {ids['local']}
    assert matching('street photo') == {ids['local'], ids['split'], ids['phrase_split']}
    assert not matching('"Lee Alex"')
    assert matching('night portrait Japan "A. Lee"') == {ids['local'], ids['resource']}
    classification = ClassificationService(db)
    classification.update(ids['local'], {'people': []})
    assert matching(SEARCH) == {ids['resource']}
    classification.update(ids['local'], {}, reset=['people'])
    assert matching(SEARCH) == {ids['local'], ids['resource']}
    classification.update(ids['local'], {'country': ['台灣']})
    assert matching(SEARCH) == {ids['resource']}
    results = catalog.list(CatalogQuery.create(q='Japan', sources=['resources']))['items']
    assert results[0]['match_reason'] == {'field': 'country', 'label': '國家／地區', 'excerpt': '日本'}


def test_qualifiers_use_exact_field_values_and_compose_with_keywords_and_filters(search_library):
    app, db, ids = search_library
    catalog = CatalogService(db)
    with db.write_transaction() as conn:
        decoy = CatalogSyncService(db)._upsert(
            conn, identity_key='decoy', source_kind='local', source_key='decoy', item_type='image',
            title='Night Portrait Japan country:日本 Alex Lee street photo', tags=[('street photo reference', 'local')],
        )
    catalog.mark_browse_data_changed(db)

    def matching(q='', **filters):
        query = CatalogQuery.create(q=q, **filters)
        return {item['id'] for item in catalog.list(query, include_facets=False)['items']}

    assert decoy in matching(SEARCH)
    assert matching(QUALIFIED_SEARCH) == {ids['local'], ids['resource']}
    assert matching('night tag:portrait') == matching('night', tags=['Portrait'])
    assert matching('night country:日本') == matching('night', attribute=['country=日本'])
    assert matching('person:"Alex Lee"', sources=['local']) == matching(attribute=['people=Alex Lee'], sources=['local'])
    assert matching('person:"Alex Lee"', sources=['resources']) == {ids['resource']}
    assert matching('TAG:"street photo"') == {ids['local']}
    assert matching('tag:portrait tag:"street photo"') == {ids['local']}
    assert matching('tag:street photo') == {ids['split']}
    assert matching('"country:日本"') == {decoy}
    assert matching('country:"Costa Rica"') == {ids['foreign']}
    for query in ('tag:port', 'country:Japan', 'country:Rica', 'person:Alex', 'night tag:',
                  'night person:""', 'night person:"Alex', 'night country:日本 country:"Costa Rica"'):
        assert not matching(query)
    assert matching(QUALIFIED_SEARCH, sources=['local'], tags=['street photo']) == {ids['local']}
    assert not matching(QUALIFIED_SEARCH, attribute=['country=Costa Rica'])

    client = app.test_client()
    first = client.get('/api/catalog/items', query_string={'q': QUALIFIED_SEARCH, 'limit': 1}).json
    second = client.get('/api/catalog/items', query_string={
        'q': QUALIFIED_SEARCH, 'limit': 1, 'cursor': first['next_cursor'],
    }).json
    assert first['total_estimate'] == second['total_estimate'] == 2
    assert {first['items'][0]['id'], second['items'][0]['id']} == {ids['local'], ids['resource']}
    assert second['next_cursor'] is None
    classification = ClassificationService(db)
    classification.update(ids['chinese'], {'people': ['Alex Lee']})
    assert matching('街拍 country:日本 person:"Alex Lee"') == {ids['chinese']}
    classification.update(ids['local'], {'people': []})
    assert matching(QUALIFIED_SEARCH) == {ids['resource']}


def test_existing_saved_search_and_collection_use_the_same_keyword_rules(search_library):
    app, db, ids = search_library
    catalog, smart = CatalogService(db), SmartCollectionService(db)
    # Persist the pre-change query shape without a search syntax or version field.
    query = {'q': SEARCH, 'mode': 'general', 'sources': ['local']}
    legacy_rules = {**empty_rules(), 'keywords': ['night portrait 日本 A. Lee', 'studio session'],
                    'filters': {'sources': ['local']}}
    with db.write_transaction() as conn:
        conn.execute(text("""INSERT INTO saved_catalog_searches
            (id,label,query_json,query_signature,is_pinned,created_at,updated_at)
            VALUES ('legacy-search','Old search',:query,'old-signature',0,'now','now')"""),
            {'query': json.dumps(query, ensure_ascii=False)})
        conn.execute(text("""INSERT INTO smart_collections (id,label,mode,description,rules_json,created_at,updated_at)
            VALUES ('custom-legacy','Old collection','general','',:rules,'now','now')"""),
            {'rules': json.dumps(legacy_rules, ensure_ascii=False)})
    saved = catalog.get_saved_search('legacy-search')
    assert saved['query']['q'] == SEARCH
    with app.test_client() as client:
        response = client.get('/navigator/views/legacy-search/', follow_redirects=True)
        assert response.status_code == 200
        soup = BeautifulSoup(response.data, 'html.parser')
        assert soup.select_one('#navigator-q')['value'] == SEARCH
        assert [item['data-navigator-item'] for item in soup.select('[data-navigator-item]')] == [ids['local']]

    rules = smart.from_query(CatalogQuery.create(**saved['query']))
    assert rules['keywords'] == [SEARCH]
    entry = smart.save('Captured search', 'general', '', rules)
    assert smart.member_ids(entry, sources=['local', 'resources'], eagle_allowed=False) == {ids['local']}
    legacy = smart.get('custom-legacy')
    assert smart.member_ids(legacy, sources=['local', 'resources'], eagle_allowed=False) == {
        ids['local'], ids['alternate'],
    }


def test_saved_search_and_collections_round_trip_qualifiers(search_library):
    app, db, ids = search_library
    catalog, smart = CatalogService(db), SmartCollectionService(db)
    query = CatalogQuery.create(q=QUALIFIED_SEARCH, mode='general', sources=['local'])
    saved = catalog.save_search('Field filters', query.public_dict())
    with app.test_client() as client:
        response = client.get(f'/navigator/views/{saved["id"]}/', follow_redirects=True)
        assert response.status_code == 200
        soup = BeautifulSoup(response.data, 'html.parser')
        assert soup.select_one('#navigator-q')['value'] == QUALIFIED_SEARCH
        assert [item['data-navigator-item'] for item in soup.select('[data-navigator-item]')] == [ids['local']]
    captured = smart.from_query(CatalogQuery.create(**catalog.get_saved_search(saved['id'])['query']))
    assert captured['keywords'] == [QUALIFIED_SEARCH]
    captured['keywords'].append('studio session')
    entry = smart.save('Field conditions', 'general', '', captured)
    reopened = smart.get(entry.key)
    assert reopened.rules['keywords'] == [QUALIFIED_SEARCH, 'studio session']
    assert smart.member_ids(reopened, sources=['local', 'resources'], eagle_allowed=False) == {
        ids['local'], ids['alternate'],
    }
    with pytest.raises(ValueError, match='填完整欄位條件'):
        smart.save('Incomplete', 'general', '', {**empty_rules(), 'keywords': ['night country:']})


def test_search_suggestions_respect_scope_aliases_and_effective_classifications(search_library):
    app, db, ids = search_library
    client = app.test_client()
    catalog = CatalogService(db)

    def choices(field, prefix='', **filters):
        response = client.get('/api/catalog/search-suggestions', query_string={
            'field': field, 'prefix': prefix, **filters,
        })
        assert response.status_code == 200
        return response.json['suggestions']

    assert choices('tag', source='resources') == ['Portrait']
    assert choices('tag', 'portraiture', source='local') == ['Portrait']
    assert choices('country', source='local') == ['Costa Rica', '日本']
    assert choices('country', 'rica', source='local') == ['Costa Rica']
    assert choices('person', 'A. Lee', source='resources') == ['Alex Lee']
    assert choices('person', 'Alex', source='local') == ['Alex Kim', 'Alex Lee']
    assert choices('person', source='local', mode='music') == []
    catalog.record_event(ids['foreign'], 'hide')
    assert choices('country', source='local') == ['日本']
    ClassificationService(db).update(ids['split'], {'people': []})
    assert choices('person', source='local') == ['Alex Lee']

    ClassificationService(db).replace_tags(ids['local'], ['Say "hi"'])
    assert choices('tag', 'say', source='local') == ['Say "hi"']
    query = CatalogQuery.create(q='tag:"Say ""hi"""', sources=['local'])
    assert [item['id'] for item in catalog.list(query)['items']] == [ids['local']]
    assert client.get('/api/catalog/search-suggestions?field=title').status_code == 400


@pytest.mark.parametrize(('width', 'ui'), [(1280, 'baseline'), (1440, 'workbench')])
def test_desktop_qualifier_autocomplete_composes_a_draft(search_library, width, ui):
    from playwright.sync_api import expect, sync_playwright
    from werkzeug.serving import make_server

    app, _db, ids = search_library
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel='chrome', headless=True)
            page = browser.new_page(viewport={'width': width, 'height': 900})
            base = f'http://127.0.0.1:{server.server_port}'
            page.goto(f'{base}/navigator/?mode=general&source=local&ui={ui}')
            original_url = page.url
            search = page.locator('#navigator-q')
            listbox = page.locator('#navigator-search-suggestions')

            search.fill('night tag:')
            expect(listbox.get_by_role('option', name='Portrait', exact=True)).to_be_visible()
            assert listbox.evaluate('list => { const b = list.getBoundingClientRect(); return b.left >= 0 && b.right <= innerWidth && b.bottom <= innerHeight; }')
            page.keyboard.insert_text('port')
            expect(listbox.get_by_role('option')).to_have_text(['Portrait'])
            search.press('ArrowDown')
            expect(listbox.get_by_role('option', selected=True)).to_have_text('Portrait')
            search.press('Enter')
            expect(search).to_have_value('night tag:Portrait ')
            expect(search).to_be_focused()
            expect(listbox).to_be_hidden()
            assert page.url == original_url

            page.keyboard.insert_text('country:')
            listbox.get_by_role('option', name='日本', exact=True).click()
            page.keyboard.insert_text('person:"Al')
            expect(listbox.get_by_role('option')).to_have_text(['Alex Kim', 'Alex Lee'])
            search.press('ArrowUp')
            search.press('Enter')
            draft = 'night tag:Portrait country:日本 person:"Alex Lee" '
            expect(search).to_have_value(draft)
            assert page.url == original_url

            # Replace just one qualifier in the middle of the existing draft.
            search.evaluate("""input => {
                const end = input.value.indexOf(' country:');
                input.setSelectionRange(end, end);
                input.dispatchEvent(new Event('input', {bubbles: true}));
            }""")
            listbox.get_by_role('option', name='Portrait', exact=True).click()
            expect(search).to_have_value(draft.replace(' country:', '  country:'))
            page.keyboard.insert_text('walk')
            with page.expect_navigation():
                search.press('Enter')
            expect(search).to_have_value(draft.replace(' country:', ' walk country:').strip())
            expect(page.locator('[data-navigator-item]')).to_have_count(1)
            expect(page.locator(f'[data-navigator-item="{ids["local"]}"]')).to_be_visible()

            page.goto(f'{base}/library/classification/?ui={ui}')
            header = page.locator('#globalSearch')
            header.fill('country:co')
            options = page.locator('#global-search-suggestions')
            expect(options.get_by_role('option')).to_have_text(['Costa Rica'])
            header.press('Escape')
            expect(options).to_be_hidden()
            expect(header).to_have_value('country:co')
            header.fill('country:cos')
            options.get_by_role('option', name='Costa Rica').click()
            expect(header).to_have_value('country:"Costa Rica" ')
            expect(header).to_be_focused()
            header.dispatch_event('compositionstart')
            header.fill('country:日')
            expect(options).to_be_hidden()
            header.dispatch_event('compositionend')
            expect(options.get_by_role('option')).to_have_text(['日本'])
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=3)


@pytest.mark.parametrize('width', [1280, 1440])
@pytest.mark.parametrize('ui', ['baseline', 'workbench'])
def test_desktop_search_enter_clear_and_back(search_library, width, ui):
    from playwright.sync_api import expect, sync_playwright
    from werkzeug.serving import make_server

    app, _db, ids = search_library
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel='chrome', headless=True)
            page = browser.new_page(viewport={'width': width, 'height': 900})
            base = f'http://127.0.0.1:{server.server_port}'
            page.goto(f'{base}/navigator/?mode=general&source=local&ui={ui}')
            initial_url = page.url
            search = page.locator('#navigator-q')
            expect(search).to_be_visible()
            search.fill(QUALIFIED_SEARCH)
            form = page.locator('#navigator-query')
            options = page.locator('.catalog-result-options > summary')
            syntax = page.locator('.search-syntax > summary')
            panel = page.locator('.search-syntax-panel')
            expect(panel).to_be_hidden()
            search.press('Tab')
            expect(form.get_by_role('button', name='搜尋', exact=True)).to_be_focused()
            page.keyboard.press('Tab')
            expect(form.get_by_role('button', name='NSFW', exact=True)).to_be_focused()
            options.press('Enter')
            syntax.press('Space')
            expect(panel.locator('dt')).to_have_text(['空格代表 AND', '雙引號搜尋片語', '指定欄位'])
            expect(panel.locator('dd').first).to_contain_text('可分別命中標題、標籤、國家或人物')
            mixed_example = '夜景 tag:街拍 country:日本 person:"Alex Lee"'
            examples = panel.locator('button[data-search-example]')
            expect(examples).to_have_text(['街拍 夜景', '"street photography"', mixed_example])
            box = panel.bounding_box()
            assert box and 0 <= box['x'] < box['x'] + box['width'] <= width
            assert 0 <= box['y'] < box['y'] + box['height'] <= 900
            page.keyboard.press('Escape')
            expect(panel).to_be_hidden()
            expect(options).to_be_focused()
            options.press('Enter')
            expect(panel).to_be_visible()
            search.click()
            expect(panel).to_be_hidden()
            expect(search).to_have_value(QUALIFIED_SEARCH)

            options.press('Enter')
            expect(panel).to_be_visible()
            syntax.press('Tab')
            expect(examples.nth(0)).to_be_focused()
            page.keyboard.press('Space')
            expect(panel).to_be_hidden()
            expect(search).to_be_focused()
            expect(search).to_have_value('街拍 夜景')

            syntax.click()
            examples.nth(1).click()
            expect(search).to_have_value('"street photography"')
            syntax.click()
            examples.nth(2).click()
            expect(panel).to_be_hidden()
            expect(search).to_be_focused()
            expect(search).to_have_value(mixed_example)
            assert search.evaluate('input => input.selectionStart === input.value.length && input.selectionEnd === input.value.length')
            assert page.url == initial_url
            assert page.locator('[data-navigator-item]').count() > 1

            search.press('Backspace')
            expect(search).to_have_value(mixed_example[:-1])
            keywords = 'night portrait Japan Alex Lee'
            search.fill(keywords)
            with page.expect_navigation():
                search.press('Enter')
            expect(search).to_have_value(keywords)
            expect(page.locator('[data-navigator-item]')).to_have_count(2)
            expect(page.locator(f'[data-navigator-item="{ids["local"]}"]')).to_be_visible()
            expect(page.locator(f'[data-navigator-item="{ids["split"]}"]')).to_be_visible()
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            options.click()
            page.locator('.navigator-advanced > summary').click()
            with page.expect_navigation():
                page.locator('a.catalog-clear').click()
            expect(search).to_have_value('')
            page.go_back()
            expect(search).to_have_value(keywords)
            expect(page.locator('[data-navigator-item]')).to_have_count(2)
            page.goto(f'{base}/library/classification/?ui={ui}')
            initial_url = page.url
            header_search = page.locator('.search-container')
            header_search.locator('summary', has_text='搜尋語法').click()
            header_search.get_by_role('button', name=f'帶入範例 {mixed_example}').click()
            expect(header_search.locator('.search-syntax-panel')).to_be_hidden()
            expect(header_search.locator('#globalSearch')).to_be_focused()
            expect(header_search.locator('#globalSearch')).to_have_value(mixed_example)
            assert page.url == initial_url
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=3)
