"""Mutually exclusive modes stay consistent across sources and read surfaces."""
import json
import os
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

from bs4 import BeautifulSoup
import pytest
from sqlalchemy import text

from run import create_app
from src.flowinone.catalog.browse import CatalogService
from src.flowinone.catalog.classification import ClassificationService
from src.flowinone.catalog.discovery import DiscoveryService
from src.flowinone.catalog.modes import ModeService, DEFAULT_RULES
from src.flowinone.catalog.query import CatalogQuery
from src.flowinone.catalog.sync import CatalogSyncService
from src.flowinone.resource_library.database import get_resource_database


@pytest.fixture
def mode_library(tmp_path, monkeypatch, automatic_eagle):
    monkeypatch.setattr('src.flowinone.web.common.compute_feature_flags', lambda: {'eagle': False, 'chrome': False, 'db': False})
    monkeypatch.setattr('src.flowinone.catalog.blueprint.is_eagle_available', lambda: True)
    app = create_app({'TESTING': True, 'FLOWINONE_CATALOG_SYNC_INLINE': False,
        'FLOWINONE_RESOURCE_DB_PATH': str(tmp_path / 'modes.db'),
        'FLOWINONE_RESOURCE_LINK_THUMBNAILS': False})
    db = get_resource_database(tmp_path / 'modes.db', migrate=True)
    sync, ids = CatalogSyncService(db), {}
    with db.write_transaction() as conn:
        for source in ('local', 'eagle', 'bookmarks', 'resources'):
            for mode in ('general', 'nsfw', 'music'):
                key = f'{source}-{mode}'
                cover_mode = 'nsfw' if source == 'local' else 'general' if mode == 'music' and source != 'bookmarks' else mode
                cover = f'/static/collection_{cover_mode}.svg'
                folder = 'Reference / hin' if (source, mode) == ('bookmarks', 'nsfw') else 'Reference / music' if key == 'bookmarks-music' else 'Reference'
                ids[key] = sync._upsert(conn, identity_key=key, source_kind=source, source_key=key,
                    item_type='web_page', title=f'Resume {key}', description='Shared reference',
                    original_url=f'https://example.test/{key}', detail_uri=f'https://example.test/{key}',
                    thumbnail_ref=cover, tags=((mode, source), ('shared', source)),
                    metadata={'folder_path': folder}, captured_at='2026-10-21')
        ids['unknown'] = sync._upsert(conn, identity_key='unknown', source_kind='resources', source_key='unknown',
            item_type='web_page', title='Unknown reference', detail_uri='https://example.test/unknown')
        ids['overlap'] = sync._upsert(conn, identity_key='overlap', source_kind='resources', source_key='overlap',
            item_type='web_page', title='Shared NSFW music reference', detail_uri='https://example.test/overlap',
            tags=(('nsfw', 'resources'), ('music', 'resources')))
    ClassificationService(db).update(ids['bookmarks-music'], {'browse_mode': ['music']})
    return app, app.test_client(), db, ids


def page(client, path):
    response = client.get(path, follow_redirects=True)
    assert response.status_code == 200
    return BeautifulSoup(response.data, 'html.parser')


def ids_for(ids, mode):
    if mode == 'music':
        return {ids['bookmarks-music']}
    return {ids[f'{source}-{mode}'] for source in ('eagle', 'bookmarks', 'resources')} | (
        {ids[key] for key in ('unknown', 'bookmarks-music', 'eagle-music', 'resources-music')}
        if mode == 'general' else {ids['overlap'], ids['local-general'], ids['local-music'], ids['local-nsfw']})


@pytest.mark.parametrize('mode', ['general', 'nsfw', 'music'])
def test_mode_partitions_all_sources_before_counts_paging_and_search(mode_library, mode):
    _app, client, db, ids = mode_library
    expected = ids_for(ids, mode)
    service = CatalogService(db)
    query = CatalogQuery.create(mode=mode, limit=1, sort='title')
    found = []
    while True:
        result = service.list(query)
        assert result['total_estimate'] == len(expected)
        found.extend(item['id'] for item in result['items'])
        if not result['next_cursor']:
            break
        query = CatalogQuery.create(**{**query.public_dict(), 'cursor': result['next_cursor']})
    assert set(found) == expected and len(found) == len(expected)
    assert service.matching_ids(query, list(ids.values())) == expected
    api = client.get('/api/catalog/items', query_string={'mode': mode})
    assert api.status_code == 200 and {item['id'] for item in api.json['items']} == expected
    for source in ('local', 'eagle', 'bookmarks', 'resources'):
        response = client.get('/api/catalog/items', query_string={'q': 'Resume', 'source': source, 'mode': mode})
        assert {item['id'] for item in response.json['items']} == {
            item for key, item in ids.items() if key.startswith(f'{source}-') and item in expected}
    other = ids['local-nsfw' if mode != 'nsfw' else 'bookmarks-music']
    assert client.get(f'/api/catalog/items/{other}?mode={mode}').status_code == 404
    same = ids['bookmarks-music' if mode == 'music' else f'eagle-{mode}']
    assert client.get(f'/api/catalog/items/{same}?mode={mode}').status_code == 200
    related = client.get(f'/api/catalog/items/{same}/related?mode={mode}').json['items']
    assert {item['id'] for item in related} <= expected
    assert bool(DiscoveryService(db).related_items(same, context=CatalogQuery.create(mode=mode))) == (mode != 'music')


def test_bookmark_related_ignores_root_and_keeps_the_anchors_mode(mode_library):
    _app, client, db, _ids = mode_library
    sync = CatalogSyncService(db)
    ids = {}
    with db.write_transaction() as conn:
        for key, title, folder, tags, source in (
            ('anchor', 'Alpine field Atlas', 'hin', ('Trail notes',), 'bookmarks'),
            ('title', 'Alpine field Index', 'hin', (), 'bookmarks'),
            ('folder', 'Marsh wildlife', 'hin', ('Trail notes',), 'bookmarks'),
            ('root', 'Kitchen supplies', 'hin', (), 'bookmarks'),
            ('other_mode', 'Alpine field Atlas', 'Leetcode刷', ('Trail notes',), 'bookmarks'),
            ('other_mode_peer', 'River training', 'Leetcode刷', ('Trail notes',), 'bookmarks'),
            ('resource', 'Alpine field Notes', '', ('Trail notes',), 'resources'),
        ):
            ids[key] = sync._upsert(conn, identity_key=key, source_kind=source, source_key=key,
                item_type='web_page', title=title, original_url=f'https://example.test/{key}',
                detail_uri=f'https://example.test/{key}',
                metadata={'folder_path': f'Bookmarks Bar / {folder}', 'browse_mode': 'nsfw' if source == 'resources' else ''},
                tags=(('Bookmarks Bar', 'chrome_folder'), (' bookmarks BAR ', 'resource'),
                      *((tag, 'user') for tag in tags)))
        for target in ('title', 'root', 'other_mode', 'resource'):
            conn.execute(text('''INSERT INTO item_relations VALUES
                (:source,:target,'metadata_similar',1,:reason,'metadata-v1','2026-11-26')'''),
                {'source': ids['anchor'], 'target': ids[target],
                 'reason': json.dumps({'shared': ['tag:bookmarks bar', 'word:alpine'] if target == 'title'
                                       else ['tag:bookmarks bar'], 'same_source': True})})
        conn.execute(text('''INSERT INTO item_relations VALUES
            (:source,:target,'metadata_similar',1,'{}','metadata-v1','2026-11-26')'''),
            {'source': ids['other_mode'], 'target': ids['anchor']})

    discovery = DiscoveryService(db)
    # No browse preference is needed to enforce the anchor's mode and source.
    related = discovery.related_items(ids['anchor'])
    assert [(item['id'], item['recommendation_reason']) for item in related] == [
        (ids['title'], '標題相近：alpine、field'), (ids['folder'], '共同標籤：Trail notes'),
    ]
    assert related[0]['reason']['kind'] == 'title' and related[1]['reason']['kind'] == 'tag'
    assert [item['id'] for item in discovery.related_items(ids['other_mode'])] == [ids['other_mode_peer']]
    assert not discovery.related_items(ids['root'])
    assert not discovery.related_items(ids['anchor'], context=CatalogQuery.create(mode='general'))

    url = f"/api/catalog/items/{ids['anchor']}/related?source=bookmarks&source=resources"
    response = client.get(url + '&mode=nsfw')
    assert response.status_code == 200
    assert [(item['id'], item['launch_source']) for item in response.json['items']] == [
        (ids['title'], 'bookmarks'), (ids['folder'], 'bookmarks'),
    ]
    assert client.get(url + '&mode=general').json['items'] == []

    discovery.rebuild_item_relations()
    with db.engine.connect() as conn:
        assert not conn.execute(text('''SELECT 1 FROM item_relations r
            JOIN catalog_items a ON a.id=r.source_item_id JOIN catalog_items b ON b.id=r.target_item_id
            WHERE a.browse_mode!=b.browse_mode LIMIT 1''')).scalar()
        assert not conn.execute(text('''SELECT 1 FROM item_relations
            WHERE source_item_id=:id AND instr(reason_json,'tag:bookmarks bar')>0'''),
            {'id': ids['anchor']}).scalar()
        assert conn.execute(text('''SELECT 1 FROM item_relations
            WHERE source_item_id=:source AND target_item_id=:target'''),
            {'source': ids['anchor'], 'target': ids['title']}).scalar() == 1


def test_bookmark_runtime_ranks_project_title_and_persisted_tags_before_one_broad_match(mode_library):
    from src.flowinone.bookmarks.auto_tags import AUTO_TAG_SOURCE

    _app, client, db, _ids = mode_library
    sync = CatalogSyncService(db)
    repository = 'https://github.com/waterways/estuary-study'
    with db.write_transaction() as conn:
        def add(key, title, tag=None, *, url=None, day=11):
            url = url or f'https://example.test/{key}'
            return sync._upsert(conn, identity_key=key, source_kind='bookmarks', source_key=key,
                item_type='web_page', title=title, original_url=url, detail_uri=url,
                tags=((tag, AUTO_TAG_SOURCE),) if tag else (), captured_at=f'2026-11-{day:02d}')

        anchor = add('coastal-anchor', 'Coastal Hydrology Atlas', '深度學習', url=repository)
        project = add('coastal-project', 'Version changelog', url=repository + '/releases', day=3)
        title = add('coastal-title', 'Coastal Hydrology Survey', day=4)
        manual_tag = add('coastal-manual', 'Training on glaciers', day=5)
        broad = {add('coastal-broad-ai', 'Prompt basics', 'AI'), add('coastal-broad-llm', 'Tokenization', 'LLM')}
        add('coastal-unrelated', 'Garden watering intervals')
    ClassificationService(db).replace_tags(manual_tag, ['深度學習'])

    endpoint = f'/api/catalog/items/{anchor}/related?source=bookmarks'
    cards = client.get(endpoint).json['items']
    assert [(card['id'], card['reason']['kind']) for card in cards[:3]] == [
        (project, 'project'), (title, 'title'), (manual_tag, 'tag'),
    ]
    assert len(cards) == 4 and cards[-1]['id'] in broad and cards[-1]['reason']['kind'] == 'broad'

    # Warm the index before editing and verify the published manual change is visible.
    edit = cards[-1]['id']
    ClassificationService(db).replace_tags(edit, ['深度學習'])
    assert [card['reason']['kind'] for card in client.get(endpoint).json['items']] == [
        'project', 'title', 'tag', 'tag', 'broad',
    ]
    extra_locations = ('Andes', 'Himalaya', 'Patagonia', 'Alaska', 'Estonia', 'Japan',
                       'Nepal', 'Canada', 'Portugal', 'Spain', 'Vietnam', 'Iceland')
    with db.write_transaction() as conn:
        for number, place in enumerate(extra_locations):
            add(f'manual-{number}', f'Glacier photographs {place}', '深度學習')
        CatalogService.mark_browse_data_changed(db, connection=conn)
    capped = client.get(endpoint).json['items']
    assert len(capped) == 15
    assert [card['id'] for card in capped[:2]] == [project, title]
    assert all(card['reason']['kind'] == 'tag' for card in capped[2:])
    assert client.get(endpoint + '&limit=1').json['items'] == capped[:1]
    assert client.get(endpoint + '&limit=70').json['items'] == capped


def test_mode_urls_saved_views_and_cursors_ignore_legacy_cookies(mode_library):
    _app, client, db, ids = mode_library
    client.set_cookie('flowinone_browse_mode', 'music')
    client.set_cookie('flowinone_media_scope', 'nsfw')
    home = client.get('/home/music/')
    assert not any('flowinone_browse_mode=' in value for value in home.headers.getlist('Set-Cookie'))
    assert page(client, '/').select_one('h1').text.startswith('General')
    assert page(client, '/home/?mode=nsfw').select_one('#browse-mode option[selected]').text == 'NSFW'
    assert client.get('/api/catalog/items?mode=nsfw').json['query']['mode'] == 'nsfw'
    assert client.get('/api/catalog/items?channel=video').json['query']['mode'] == 'general'
    assert client.get('/api/browse-mode?mode=nsfw').json['mode'] == 'nsfw'
    saved = CatalogService(db).save_search('NSFW reference', CatalogQuery.create(mode='nsfw').public_dict())
    result = page(client, '/navigator/views/' + saved['id'] + '/')
    assert {node['data-navigator-item'] for node in result.select('[data-navigator-item]')} == ids_for(ids, 'nsfw')
    first = CatalogService(db).list(CatalogQuery.create(mode='nsfw', limit=1))
    result = client.get('/api/catalog/items', query_string={'mode': 'nsfw', 'limit': 1, 'cursor': first['next_cursor']})
    assert result.status_code == 200 and result.json['query']['mode'] == 'nsfw'
    assert first['items'][0]['id'] != result.json['items'][0]['id']
    assert client.get('/api/catalog/items?mode=invalid').status_code == 400
    assert client.get('/api/catalog/items?mode=nsfw&mode=music').status_code == 400


@pytest.mark.parametrize('mode', ['general', 'nsfw', 'music'])
def test_home_covers_counts_and_collections_obey_mode_and_sources(mode_library, mode):
    _app, client, _db, _ids = mode_library
    home = page(client, '/home/' + mode + '/?source=local&source=bookmarks')
    assert not home.select('[data-navigator-item]')
    assert home.select_one('h1').text.startswith({'general': 'General', 'nsfw': 'NSFW', 'music': 'music'}[mode])
    expected_cover = '/static/collection_' + mode + '.svg'
    for card in home.select('[data-collection]'):
        # Site tiles are replaced by the Collection's neutral cover.
        fallback = '/static/collection_career.svg' if card['data-collection'] == 'career' else expected_cover
        assert card.select_one('.collection-cover img')['src'] in {expected_cover, fallback}
    expected_count = {'general': 2, 'nsfw': 4, 'music': 1}[mode]
    assert all(f'{expected_count} 筆網頁／其他' in node.text for node in home.select('.home-counts'))
    for link in home.select('[data-collection]'):
        result = page(client, link['href'])
        payload = json.loads(result.select_one('[data-navigator-query-payload]')['data-navigator-query-payload'])
        assert payload['mode'] == mode and payload['sources'] == ['local', 'bookmarks']
    if mode != 'general':
        assert page(client, '/collections/career/?mode=' + mode).select_one('h1').text.startswith({'nsfw': 'NSFW', 'music': 'music'}[mode])


def test_manual_override_source_rules_folders_audio_and_album_inheritance(mode_library):
    _app, _client, db, ids = mode_library
    service, modes = CatalogService(db), ModeService(db)
    classification = ClassificationService(db)
    classification.update(ids['overlap'], {'browse_mode': ['music']})
    assert modes.matching_ids([ids['overlap']], 'nsfw') == {ids['overlap']}
    classification.update(ids['overlap'], {}, reset=['browse_mode'])
    assert modes.matching_ids([ids['overlap']], 'nsfw') == {ids['overlap']}
    with db.write_transaction() as conn:
        new = {}
        for key, source, path, metadata in [
            ('folder-nsfw', 'bookmarks', '', {'folder_path': 'Work / hin / More'}),
            ('local-music-folder', 'local', 'Music/Set/track.mp4', {}),
            ('folder-music', 'bookmarks', '', {'folder_path': 'Work / Music / Sets'}),
            ('music-tag', 'bookmarks', '', {}),
            ('audio', 'local', 'Recordings/track.flac', {}),
            ('not-nsfw', 'resources', 'HTML/History/article.html', {}),
            ('spoof', 'bookmarks', '', {}),
        ]:
            new[key] = CatalogSyncService(db)._upsert(conn, identity_key=key, source_kind=source, source_key=key,
                source_path=path, metadata=metadata, title=key, item_type='file',
                original_url='https://example.test/music.youtube.com/' if key == 'spoof' else '',
                tags=(('音樂', 'bookmark_auto'),) if key == 'music-tag' else ())
        conn.execute(text('INSERT INTO catalog_album_members VALUES(:parent,:child)'),
            {'parent': ids['local-general'], 'child': new['not-nsfw']})
    classification.update(ids['local-general'], {'browse_mode': ['NSFW']})
    assert modes.matching_ids(list(new.values()), 'nsfw') == {new['folder-nsfw'], new['not-nsfw'], new['local-music-folder'], new['audio']}
    assert modes.matching_ids(list(new.values()), 'music') == {new['folder-music']}
    assert modes.matching_ids(list(new.values()), 'general') == {new[key] for key in ('spoof', 'music-tag', 'folder-music')}
    classification.update(new['not-nsfw'], {'browse_mode': ['General']})
    assert modes.matching_ids([new['not-nsfw']], 'general') == {new['not-nsfw']}
    # A rule update invalidates a previously cached count, without touching origins.
    original = service.list(CatalogQuery.create(mode='nsfw'))['total_estimate']
    rules = modes.rules()
    rules['nsfw']['tags'].append('general')
    modes.save_rules(rules)
    assert service.list(CatalogQuery.create(mode='nsfw'))['total_estimate'] > original


def test_bookmark_sync_persists_hin_mode_and_moves_shared_items(mode_library, monkeypatch):
    from types import SimpleNamespace
    from src.flowinone.catalog import sync as sync_module
    from src.flowinone.catalog.source_records import filter_source_records

    _app, _client, db, _ids = mode_library
    sync, modes = CatalogSyncService(db), ModeService(db)
    url = 'https://open.spotify.com/track/test'
    identity, _ = sync._url_identity(url)
    with db.write_transaction() as conn:
        item = sync._upsert(conn, identity_key=identity, source_kind='resources', source_key='shared-bookmark',
                            item_type='web_page', title='Shared bookmark', original_url=url)
    assert modes.resolved(item) == 'General'
    records = [
        {'url': url, 'title': 'Shared bookmark', 'folder_path': 'Bookmarks Bar / hin / Nested'},
        {'url': url, 'title': 'Duplicate outside hin', 'folder_path': 'Bookmarks Bar / hiding'},
        {'url': 'https://www.youtube.com/watch?v=music', 'title': 'Acoustic version', 'folder_path': 'Bookmarks Bar / MUSIC'},
        {'url': 'https://www.youtube.com/watch?v=lecture', 'title': 'A lecture', 'folder_path': 'Bookmarks Bar'},
    ]
    monkeypatch.setattr(sync_module, 'iter_chrome_bookmark_records', lambda: iter(records))
    monkeypatch.setattr(sync_module, 'lookup_thumbnail_for_bookmark',
                        lambda *args: SimpleNamespace(route=None, sub_type=None))
    assert sync.sync(('bookmarks',))['bookmarks']['status'] == 'complete'
    assert modes.resolved(item) == 'NSFW'
    records.pop(0)
    assert sync.sync(('bookmarks',))['bookmarks']['status'] == 'complete'
    assert modes.resolved(item) == 'General'
    assert not modes.matching_ids([item], 'music')
    records[0]['folder_path'] = 'Bookmarks Bar / Music / Favorites'
    assert sync.sync(('bookmarks',))['bookmarks']['status'] == 'complete'
    assert modes.resolved(item) == 'General'
    query = CatalogQuery.create(channel='music', sources=['resources', 'bookmarks'])
    from src.flowinone.catalog.presentation import visible_items
    service = CatalogService(db)
    cards = visible_items(service, service.list(query), query)
    assert {row['launch_source'] for row in cards} == {'bookmarks'}
    assert 'Acoustic version' in {row['title'] for row in cards}
    assert 'A lecture' not in {row['title'] for row in cards}
    assert service.list(CatalogQuery.create(channel='music', sources=['resources']))['items'] == []
    assert filter_source_records(db, [{'id': item}], 'resources', 'music', mode_only=True) == []
    classification = ClassificationService(db)
    classification.update(item, {'browse_mode': ['NSFW']})
    assert modes.resolved(item) == 'General'
    classification.update(item, {}, reset=['browse_mode'])
    with db.engine.connect() as conn:
        assert conn.execute(text('SELECT browse_mode FROM catalog_items WHERE id=:id'), {'id': item}).scalar_one() == 'general'
        assert conn.execute(text('SELECT COUNT(*) FROM catalog_browse_mode_dirty')).scalar_one() == 0

    def unexpected_classification(*args):
        pytest.fail('Indexed read invoked the write-time classifier')

    monkeypatch.setattr(ModeService, 'expression', unexpected_classification)
    query = CatalogQuery.create(mode='music', sources=['bookmarks'])
    assert CatalogService(db).matching_ids(query, [item]) == {item}
    assert item in {row['id'] for row in CatalogService(db).list(query)['items']}
    assert modes.matching_ids([item], 'music') == {item}
    assert modes.resolved(item) == 'General'
    folders = [
        {'name': 'hin', 'media_type': 'folder', 'folder_labels': ['Bookmarks Bar', 'hin']},
        {'name': 'Nested', 'media_type': 'folder', 'path_display': 'Bookmarks Bar / hin / Nested'},
        {'name': 'hindsight', 'media_type': 'folder', 'path_display': 'Bookmarks Bar / hindsight'},
    ]
    assert [folder['name'] for folder in filter_source_records(db, folders, 'bookmarks', 'nsfw')] == ['hin', 'Nested']


def test_mode_switch_clears_incompatible_collection_and_preserves_sources(mode_library):
    _app, client, _db, _ids = mode_library
    home = page(client, '/home/?source=local&source=bookmarks')
    csrf = home.select_one('#browse-mode-form input[name=csrf_token]')['value']
    assert client.post('/browse-mode/', data={'mode': 'nsfw'}).status_code == 403
    response = client.post('/browse-mode/', data={
        'csrf_token': csrf, 'mode': 'nsfw',
        'return_to': '/navigator/?target=collection:career&source=local&source=bookmarks&mode=general&media=page&cursor=old&context=old',
    })
    assert response.status_code == 303
    params = parse_qs(urlsplit(response.location).query)
    assert params['mode'] == ['nsfw'] and params['source'] == ['local', 'bookmarks']
    assert not {'target', 'cursor', 'context', 'media'} & params.keys()
    assert page(client, response.location).body['data-browse-mode'] == 'nsfw'
    assert page(client, '/home/').select_one('h1').text.startswith('General')


@pytest.mark.parametrize('channel', ['', 'general'])
def test_navigator_search_scope_buttons_switch_mode_with_filters(mode_library, channel):
    _app, client, _db, ids = mode_library
    params = [('q', 'Resume'), ('tags', 'shared'), ('source', 'local'), ('source', 'resources')]
    if channel:
        params.append(('channel', channel))
    current = page(client, '/navigator/?' + urlencode(params))
    assert current.select('[data-navigator-item]')
    scope = current.select_one('#navigator-query #navigator-browse-scope')
    assert scope.select_one('button[aria-pressed=true]')['value'] == 'general'
    switch = scope.select_one('button[value=nsfw]')
    assert not switch.has_attr('disabled')
    form = current.find('form', id=switch['form'])
    fields = {field['name']: field['value'] for field in form.select('input[type=hidden]')}
    changed = client.post(form['action'], data={**fields, switch['name']: switch['value']})
    assert changed.status_code == 303
    assert parse_qs(urlsplit(changed.location).query) == {
        'q': ['Resume'], 'tags': ['shared'], 'source': ['local', 'resources'],
        'mode': ['nsfw'], 'resume_scroll': ['0'],
    }
    result = page(client, changed.location)
    assert result.select_one('#navigator-browse-scope button[aria-pressed=true]')['value'] == 'nsfw'
    assert {card['data-navigator-item'] for card in result.select('[data-navigator-item]')} == {
        ids['local-general'], ids['local-music'], ids['local-nsfw'], ids['resources-nsfw'],
    }


def test_source_pages_and_readable_resources_use_the_same_mode(mode_library, monkeypatch):
    _app, client, _db, ids = mode_library
    monkeypatch.setattr('src.flowinone.web.common.compute_feature_flags', lambda: {'chrome': True})
    records = [{'id': key, 'name': 'Resume ' + key, 'media_type': 'bookmark', 'url': 'https://example.test/' + key}
               for key in ('bookmarks-general', 'bookmarks-nsfw', 'bookmarks-music')]
    monkeypatch.setattr('src.flowinone.web.chrome.get_chrome_bookmarks', lambda *args, **kwargs: ({'name':'Source'}, records))
    for mode in ('general', 'nsfw', 'music'):
        source = page(client, '/chrome/?mode=focus-work&browse_mode=' + mode)
        assert [card.select_one('h3').text for card in source.select('.gallery-card')] == (['Resume bookmarks-general', 'Resume bookmarks-music'] if mode == 'general' else ['Resume bookmarks-' + mode])
    resource = client.post('/api/resources', json={'url':'https://example.test/actual-resource','title':'Resource','enqueue':False}).json['resource']
    with _db.engine.connect() as conn:
        item = conn.execute(text("SELECT catalog_item_id FROM catalog_origins WHERE source_kind='resources' AND source_key=:id"), {'id':resource['id']}).scalar()
    ClassificationService(_db).update(item, {'browse_mode': ['NSFW']})
    assert client.get(resource['detail_url']).status_code == 404
    assert client.get(resource['detail_url'], query_string={'mode': 'nsfw'}).status_code == 200
    assert client.get(resource['detail_url'], query_string={'return_to': '/navigator/?mode=nsfw'}).status_code == 200


def test_eagle_folder_snapshot_is_library_bound_and_includes_descendants(mode_library):
    _app, _client, db, _ids = mode_library
    with db.write_transaction() as conn:
        conn.execute(text("INSERT INTO catalog_sync_state(source_kind,source_signature,status,item_count,synced_at) VALUES('eagle','library-one','complete',1,'2026-10-21')"))
        snapshot = {'library':'library-one','folders':{'root':{'name':'NSFW','parent_id':None},'child':{'name':'More','parent_id':'root'}}}
        conn.execute(text("INSERT INTO runtime_state(component,heartbeat_at,metadata_json) VALUES('eagle_mode_folders','now',:value)"), {'value': json.dumps(snapshot)})
        item = CatalogSyncService(db)._upsert(conn, identity_key='nested-eagle', source_kind='eagle', source_key='nested-eagle',
            item_type='image', title='Nested', metadata={'folders':['child']})
    assert ModeService(db).matching_ids([item], 'nsfw') == {item}
    with db.write_transaction() as conn:
        conn.execute(text("UPDATE catalog_sync_state SET source_signature='other-library' WHERE source_kind='eagle'"))
    assert ModeService(db).matching_ids([item], 'nsfw') == set()


def test_rules_settings_validate_preserve_inputs_and_legacy_resource_search_obeys_mode(mode_library):
    _app, client, db, _ids = mode_library
    settings = page(client, '/library/modes/')
    csrf = settings.select_one('.mode-rules-form input[name=csrf_token]')['value']
    rules = {f'{mode}_{kind}': '\n'.join(values) for mode, group in DEFAULT_RULES.items() for kind, values in group.items()}
    invalid = {**rules, 'nsfw_domains': 'https://invalid.example/path', 'csrf_token': csrf}
    error = client.post('/library/modes/', data=invalid)
    assert error.status_code == 400
    assert BeautifulSoup(error.data, 'html.parser').select_one('#nsfw-domains').text == invalid['nsfw_domains']
    assert client.post('/library/modes/', data={**rules, 'csrf_token': csrf}).status_code == 302
    resources = {}
    for mode, label in [('nsfw', 'NSFW'), ('music', 'music'), ('general', 'General')]:
        resource = client.post('/api/resources', json={
            'url': f'https://example.test/legacy-{mode}', 'title': 'Legacy reference ' + mode, 'enqueue': False,
        }).json['resource']
        with db.engine.connect() as conn:
            item = conn.execute(text("SELECT catalog_item_id FROM catalog_origins WHERE source_kind='resources' AND source_key=:key"), {'key': resource['id']}).scalar()
        ClassificationService(db).update(item, {'browse_mode': [label]})
        resources[mode] = resource['id']
    for mode in resources:
        search = client.post('/api/search?mode=' + mode, json={'q':'Legacy', 'per_page':3}).json
        expected = {'music': set(), 'nsfw': {resources['nsfw']}, 'general': {resources['general'], resources['music']}}[mode]
        assert search['total'] == len(expected) and {item['id'] for item in search['items']} == expected
        other = resources['nsfw' if mode != 'nsfw' else 'general']
        assert client.get(f'/api/resources/{other}/similar?mode={mode}').status_code == 404
    assert client.post('/api/search?source=local', json={'q':'Legacy'}).json == {'items': [], 'total': 0}


@pytest.mark.parametrize('width', [1280, 1440])
@pytest.mark.parametrize('ui', ['baseline', 'workbench'])
def test_mode_desktop_selection_reload_sources_search_and_recommendations(mode_library, width, ui):
    from threading import Thread
    from werkzeug.serving import make_server
    playwright = pytest.importorskip('playwright.sync_api')
    app, _client, _db, ids = mode_library
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    capture = Path(os.environ['FLOWINONE_REVIEW_DIR']) if os.environ.get('FLOWINONE_REVIEW_DIR') else None
    if capture:
        capture.mkdir(parents=True, exist_ok=True)
    try:
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(channel='chrome', headless=True)
            context = browser.new_context(viewport={'width':width,'height':900})
            page = context.new_page()
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            base = f'http://127.0.0.1:{server.server_port}'
            for mode, label in [('music','music'),('nsfw','NSFW'),('general','General')]:
                legacy = {'general': 'non-h', 'nsfw': 'h'}.get(mode, mode)
                page.goto(base + '/home/' + legacy + '/?ui=' + ui, wait_until='networkidle')
                assert page.locator('h1').inner_text().startswith(label)
                assert urlsplit(page.url).path == f'/home/{mode}/'
                assert page.locator('.app-nav #browse-mode').input_value() == mode
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                if capture:
                    page.screenshot(path=str(capture / f'home-{mode}-{ui}-{width}.png'), full_page=True)
                page.locator('[data-collection$="-all"]').click()
                page.wait_for_load_state('networkidle')
                assert page.locator('body').get_attribute('data-browse-mode') == mode
                assert page.locator('#browse-mode').count() == 0
                assert {node for node in page.locator('[data-navigator-item]').evaluate_all('(nodes)=>nodes.map(n=>n.dataset.navigatorItem)')} == ids_for(ids, mode)
                page.locator('#navigator-q').fill('Resume')
                page.locator('#navigator-q').press('Enter')
                page.wait_for_load_state('networkidle')
                assert page.locator('[data-navigator-item]').count() == {'music': 1, 'nsfw': 6, 'general': 6}[mode]
                if mode != 'music':
                    source = 'local' if mode == 'nsfw' else 'resources'
                    card = page.locator(f'[data-card-source="{source}"]').first
                    card.hover()
                    card.locator("[data-gallery-detail-open]").first.click()
                    page.locator('[data-gallery-detail-content]:not([hidden])').wait_for()
                    page.locator('[data-gallery-detail-related] button').first.wait_for()
                    assert page.locator('[data-gallery-detail-related] button').count() >= 3
                    page.keyboard.press('Escape')
                bookmark = page.locator('#item-' + ids['bookmarks-' + mode])
                bookmark.hover()
                bookmark.locator('[data-gallery-detail-open]').first.click()
                related = page.locator('[data-gallery-detail-related]')
                related.get_by_text("目前條件下沒有相關內容。", exact=False).wait_for()
                assert related.locator("button").count() == 0
                page.keyboard.press('Escape')
                if capture:
                    page.screenshot(path=str(capture / f'search-{mode}-{ui}-{width}.png'), full_page=True)
                page.reload(wait_until='networkidle')
                assert page.locator('body').get_attribute('data-browse-mode') == mode
            second = context.new_page()
            second.on('pageerror', lambda error: errors.append(str(error)))
            second.goto(base + f'/navigator/?mode=nsfw&source=resources&limit=1&ui={ui}')
            page.goto(base + f'/home/nsfw/?source=bookmarks&ui={ui}')
            with page.expect_navigation(wait_until='networkidle'):
                page.locator('#browse-mode').select_option('general')
            assert urlsplit(page.url).path == '/home/general/'
            assert parse_qs(urlsplit(page.url).query)['source'] == ['bookmarks']

            def check_other():
                assert second.evaluate("window.FlowinoneBrowsePaths.isBrowsePath(location.pathname)")
                args = parse_qs(urlsplit(second.url).query)
                assert args['mode'] == ['nsfw'] and args['source'] == ['resources']
                assert second.locator('body').get_attribute('data-browse-mode') == 'nsfw'
                assert second.locator('[data-card-source=resources]').count() == 1

            second.bring_to_front()
            second.reload()
            check_other()
            second.locator('#navigator-q').fill('Reference')
            with second.expect_navigation():
                second.locator('#navigator-q').press('Enter')
            check_other()
            following = second.locator('[data-browse-next]').get_attribute('href')
            second.goto(base + following)
            check_other()
            second.go_back()
            check_other()
            second.go_forward()
            check_other()
            assert 'cursor=' in second.url
            page.bring_to_front()
            page.reload()
            assert page.locator('#browse-mode').input_value() == 'general'
            page.go_back()
            assert urlsplit(page.url).path == '/home/nsfw/'
            playwright.expect(page.locator('#browse-mode')).to_have_value('nsfw')
            page.go_forward()
            assert page.locator('#browse-mode').input_value() == 'general'
            page.goto(base + '/library/modes/?mode=nsfw&ui=' + ui, wait_until='networkidle')
            assert page.locator('#browse-mode, #media-browse-scope').count() == 0
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            if capture:
                page.screenshot(path=str(capture / f'settings-{ui}-{width}.png'), full_page=True)
            page.get_by_role('button', name='儲存模式規則', exact=True).click()
            page.wait_for_load_state('networkidle')
            assert page.locator('[role="status"]').filter(has_text='模式規則已儲存').is_visible()
            assert not errors
            browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=3)


@pytest.mark.parametrize(('old', 'current'), [('h', 'nsfw'), ('non-h', 'general')])
def test_legacy_browse_links_keep_filters_and_membership(mode_library, old, current):
    _, client, db, ids = mode_library
    response = client.get('/api/catalog/items', query_string={'mode': old}, follow_redirects=True)
    assert response.history[0].status_code == 308
    assert response.json['query']['mode'] == current
    assert {row['id'] for row in response.json['items']} == ids_for(ids, current)
    for path in ('/home/{}/collections/', '/collections/{}-all/'):
        result = client.get(path.format(old))
        assert result.location == path.format(current)
    url = '/navigator/?' + urlencode([
        ('target', f'collection:{old}-all'), ('mode', old), ('source', 'local'), ('source', 'resources'),
        ('q', 'non-h'), ('bookmark_group', 'h'), ('return_to', '/navigator/?mode=h&channel=video')])
    params = parse_qs(urlsplit(client.get(url).location).query)
    assert params == {'target': [f'collection:{current}-all'], 'mode': [current],
                      'source': ['local', 'resources'], 'q': ['non-h'], 'bookmark_group': ['h'],
                      'return_to': ['/navigator/?mode=nsfw&channel=video']}
    assert client.get('/chrome/?mode=h&browse_mode=h').location == '/chrome/?mode=h&browse_mode=nsfw'
    assert client.get('/navigator/?entry=non-h&channel=non-h').location == '/navigator/?entry=general&channel=general'
    assert client.get('/static/collection_h.svg', follow_redirects=True).status_code == 200
    service = ModeService(db)
    assert service.record_mode({'browse_mode': old}) == current
    assert service.record_mode({'tags': ['mode:h']}) == 'nsfw'
    assert service.record_mode({'tags': ['h']}) == 'nsfw'


def test_legacy_collection_digests_and_cursor_signatures(mode_library):
    from hashlib import sha256
    from src.flowinone.catalog.collection_candidates import candidate

    _, client, db, _ = mode_library
    for old, current, label, previous_label in [('non-h', 'general', 'General', 'non-H'), ('h', 'nsfw', 'NSFW', 'H')]:
        entry = candidate(current, 'Title', 'topic', 'Reason', {'tags': ['h']}, ()).collection
        digest = sha256(json.dumps([old, entry.rules], sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:24]
        old_key = f'auto-{old}-{digest}'
        assert client.get(f'/collections/{old_key}/').location == f'/collections/{entry.key}/'
        query = CatalogQuery.create(mode=current, target='collection:' + entry.key,
                                    attribute=['browse_mode=' + label])
        previous = {**query.public_dict(), 'mode': old, 'target': 'collection:' + old_key,
                    'attribute': ['browse_mode=' + previous_label], 'limit': None, 'cursor': None}
        assert query.signature() == sha256(json.dumps(previous, sort_keys=True).encode()).hexdigest()[:20]
        response = client.get('/navigator/', query_string={'attribute': previous['attribute']})
        assert parse_qs(urlsplit(response.location).query)['attribute'] == ['browse_mode=' + label]
        with db.write_transaction() as conn:
            item = CatalogSyncService(db)._upsert(conn, identity_key='legacy-' + old, source_kind='resources',
                source_key='legacy-' + old, item_type='web_page', title='Example', metadata={'browse_mode': old})
        assert ModeService(db).resolved(item) == label


def test_local_always_nsfw_until_origin_goes_stale(mode_library):
    _, client, db, ids = mode_library
    item = ids['local-general']
    ClassificationService(db).update(item, {'browse_mode': ['General']})
    assert client.get(f'/api/catalog/items/{item}?mode=general').status_code == 404
    assert client.get(f'/api/catalog/items/{item}?mode=nsfw').status_code == 200
    assert ModeService(db).record_mode({'browse_mode': 'general'}, 'local') == 'nsfw'
    with db.write_transaction() as conn:
        conn.execute(text("UPDATE catalog_origins SET stale=1 WHERE catalog_item_id=:id"), {'id': item})
    assert ModeService(db).matching_ids([item], 'general') == {item}


def test_active_local_origin_overrides_general_bookmark(mode_library):
    _, _, db, ids = mode_library
    item = ids['bookmarks-general']
    modes = ModeService(db)
    assert modes.resolved(item) == 'General'
    with db.write_transaction() as conn:
        assert CatalogSyncService(db)._upsert(
            conn, identity_key='bookmarks-general', source_kind='local', source_key='shared-local',
            item_type='image', title='Shared example', metadata={'browse_mode': 'general'},
        ) == item
    assert modes.resolved(item) == 'NSFW'
    with db.write_transaction() as conn:
        conn.exec_driver_sql("UPDATE catalog_origins SET stale=1 WHERE source_kind='local' AND source_key='shared-local'")
    assert modes.resolved(item) == 'General'


def test_bookmark_domain_or_folder_tracks_rules_and_active_origins(mode_library):
    _, client, db, ids = mode_library
    modes = ModeService(db)
    sync = CatalogSyncService(db)
    domain = 'listed.example'
    url = 'https://LISTED.example:443/watch'
    with db.write_transaction() as conn:
        for key, address in [('match', url), ('sub', 'https://sub.listed.example/'),
                             ('path', 'https://other.example/listed.example')]:
            ids[key] = sync._upsert(conn, identity_key=key, source_kind='bookmarks', source_key=key,
                item_type='bookmark', title=key, original_url=address, metadata={'folder_path': 'Music'})
    item = ids['match']
    assert modes.resolved(item) == 'General'
    rules = modes.rules()
    rules['nsfw']['domains'] = [domain]
    modes.save_rules(rules)
    assert client.get(f'/api/catalog/items/{item}?mode=general').status_code == 404
    assert client.get(f'/api/catalog/items/{item}?mode=nsfw').status_code == 200
    assert modes.record_mode({'url': url}, 'bookmarks') == 'nsfw'
    assert modes.record_mode({'original_url': url}, 'bookmarks') == 'nsfw'
    assert modes.resolved(ids['bookmarks-nsfw']) == 'NSFW'
    assert modes.resolved(ids['sub']) == modes.resolved(ids['path']) == 'General'
    rules['nsfw']['domains'] = []
    modes.save_rules(rules)
    assert modes.resolved(item) == 'General'
    rules['nsfw']['domains'] = [domain]
    modes.save_rules(rules)
    with db.write_transaction() as conn:
        sync._upsert(conn, identity_key='match', source_kind='bookmarks', source_key='other',
            item_type='bookmark', title='Other', original_url='https://other.example/')
    assert modes.resolved(item) == 'NSFW'
    with db.write_transaction() as conn:
        conn.exec_driver_sql("UPDATE catalog_origins SET stale=1 WHERE source_kind='bookmarks' AND source_key='match'")
    assert modes.resolved(item) == 'General'
