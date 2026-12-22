"""Both media channels share the same closed Navigator browse contract."""
import json
from urllib.parse import parse_qs, urlencode, urlsplit

from bs4 import BeautifulSoup
import pytest

from run import create_app
from src.flowinone.catalog.browse import CatalogService
from src.flowinone.catalog.channels import CHANNEL_LABELS
from src.flowinone.catalog.query import CatalogQuery
from src.flowinone.catalog.sync import CatalogSyncService
from src.flowinone.catalog.targets import BrowseTargetService
from src.flowinone.resource_library.database import get_resource_database
from src.flowinone.resource_library.service import ResourceService
from src.flowinone.web.browse_sources import SOURCE_OPTIONS


@pytest.fixture(params=['video', 'album'])
def channel_library(tmp_path, monkeypatch, request, automatic_eagle, automatic_local):
    channel = request.param
    from src.file_handler.thumbnails import extensions
    provider = tmp_path / 'album_rules.py'
    provider.write_text('def media_url_rules():\n    return {"album": (("gallery.example", "/albums/%"),)}\n')
    monkeypatch.setenv(extensions.LOCAL_PROVIDER_ENV, str(provider))
    root = tmp_path / 'media'
    for name in ('Watch', 'Distractions', 'Unindexed'):
        (root / name).mkdir(parents=True)
    monkeypatch.setattr('src.flowinone.config.DB_route_external', str(root))
    monkeypatch.setattr('src.flowinone.config.DB_route_internal', '')
    monkeypatch.setattr(CatalogService, '_eagle_allowed', lambda self: True)
    monkeypatch.setattr('src.flowinone.catalog.blueprint.is_eagle_available', lambda: True)
    monkeypatch.setattr('src.flowinone.catalog.presentation.resolve_bookmark_ids', lambda *args: [])
    library = 'a' * 64
    monkeypatch.setattr(BrowseTargetService, 'eagle_library', lambda self: library)
    monkeypatch.setattr('src.flowinone.catalog.folders.get_eagle_catalog_folders', lambda **kw: (library, {
        'watch': {'name': 'Watch', 'parent_id': None},
        'distractions': {'name': 'Distractions', 'parent_id': None},
    }))
    app = create_app({'TESTING': True, 'FLOWINONE_CATALOG_SYNC_INLINE': False,
                      'FLOWINONE_RESOURCE_DB_PATH': str(tmp_path / 'videos.db'),
                      'FLOWINONE_RESOURCE_LINK_THUMBNAILS': False})
    # Patch after route imports so other modules cannot retain this fixture's stub.
    monkeypatch.setattr('src.flowinone.web.common.compute_feature_flags', lambda: {
        'eagle': True, 'chrome': False, 'youtube': False, 'db': True,
    })
    db = get_resource_database(tmp_path / 'videos.db')
    resources = {}
    for mode in ('general', 'nsfw'):
        url = (f'https://www.youtube.com/watch?v=resources-{mode}' if channel == 'video' else
               f'https://gallery.example/albums/resources-{mode}')
        resources[mode] = ResourceService(db, link_thumbnail_cache=False).create_url(
            url, title=f'Reference resources-{mode}', enqueue=False,
        )['resource']
    ids, sync = {}, CatalogSyncService(db)
    with db.write_transaction() as conn:
        for mode in ('general', 'nsfw', 'music'):
            sources = ('bookmarks',) if mode == 'music' else ('local', 'eagle', 'bookmarks', 'resources')
            for source in sources:
                for category in ('video', 'image', 'album', 'page'):
                    key = f'{source}-{mode}-{category}'
                    folder = 'Watch' if category == channel else 'Distractions'
                    kind = 'web_page' if category == 'page' or source in ('bookmarks', 'resources') else category
                    url = (f'https://www.youtube.com/watch?v={source}-{mode}' if category == 'video' else
                           f'https://gallery.example/albums/{source}-{mode}' if category == 'album' else f'https://example.test/{key}')
                    source_key = resources[mode]['id'] if source == 'resources' and category == channel else key
                    detail = (f'/video/Watch/{key}.mp4' if source == 'local' and category == 'video' else
                              f'/EAGLE_video/{key}/' if source == 'eagle' and category == 'video' else
                              f'/image/{folder}/{key}.jpg' if source == 'local' else
                              f'/EAGLE_image/{key}/' if source == 'eagle' else
                              f'/resources/{source_key}/' if source == 'resources' else url)
                    identity = sync._url_identity(url)[0] if source in ('bookmarks', 'resources') else key
                    ids[key] = sync._upsert(conn, identity_key=identity, source_kind=source, source_key=source_key,
                        source_path=f'{folder}/{key}.mp4' if source == 'local' else None,
                        item_type=kind, title=f'Reference {key}', original_url=url if source in ('bookmarks', 'resources') else '',
                        detail_uri=detail, tags=((mode, source), ('shared', source),
                                                ('channel-topic' if category == channel else 'other-topic', source)),
                        metadata={'folder_path': f'Bookmarks Bar / {folder}' +
                                  (' / hin' if (source, mode) == ('bookmarks', 'nsfw') else ' / music' if mode == 'music' else ''),
                                  'folders': [folder.lower()]},
                        thumbnail_ref='/static/collection_general.svg', duration_seconds=60)
    from src.flowinone.catalog.classification import ClassificationService
    for category in ('video', 'image', 'album', 'page'):
        ClassificationService(db).update(ids[f'bookmarks-music-{category}'], {'browse_mode': ['music']})
    catalog = CatalogService(db)
    for key, item_id in ids.items():
        if key.startswith('local-'):
            catalog.record_event(item_id, 'favorite')
    catalog.record_event(ids[f'local-general-{channel}'], 'view')

    def loader(key, *args):
        return ({'name': 'Reference video', 'tags': ['shared']},
                {'name': 'Reference video', 'relative_path': key, 'source_url': '/static/default_thumbnail.svg',
                 'thumbnail_route': '/static/collection_general.svg', 'mime_type': 'video/mp4'})
    monkeypatch.setattr('src.flowinone.web.media.get_video_details', loader)
    monkeypatch.setattr('src.flowinone.web.eagle.get_eagle_video_details', loader)
    return app, db, ids, resources, library, channel


def soup(client, url):
    response = client.get(url, follow_redirects=True)
    assert response.status_code == 200
    return BeautifulSoup(response.data, 'html.parser')


def params(url):
    return parse_qs(urlsplit(url).query)


@pytest.mark.parametrize('channel_library', ['video'], indirect=True)
def test_eagle_refresh_metadata_is_filterable_in_video_channel(channel_library):
    from src.flowinone.catalog.classification import import_metadata

    app, db, ids, _, _, _ = channel_library
    first = 'eagle-general-video'
    second = 'eagle-nsfw-video'
    refresh = {'fieldCoverage': {'version': 1, 'statuses': {
        'people': 'found', 'topics': 'found', 'tags': 'found',
    }, 'values': {'people': ['Alex Lee'], 'topics': ['Conservation'], 'tags': ['Botany']}}}
    with db.write_transaction() as conn:
        tag_only = CatalogSyncService(db)._upsert(
            conn, identity_key='tag-only-video', source_kind='eagle', source_key='tag-only-video',
            item_type='video', title='Another video', detail_uri='/EAGLE_video/tag-only-video/',
            tags=[('Botany', 'eagle')],
        )
        for key in (first, second, 'eagle-general-image'):
            import_metadata(conn, ids[key], source=f'eagle:{key}',
                            description=json.dumps({'metadata': refresh}), url='https://example.test/work')

    client = app.test_client()
    url = '/navigator/?channel=video&mode=general&source=eagle'

    def assert_results(result, *expected):
        cards = [card['data-navigator-item'] for card in result.select('[data-navigator-item]')]
        assert result.select_one('#navigator-results-heading').get_text(strip=True) == f'{len(expected)} 部影片'
        assert sorted(cards) == sorted(expected)

    people_url = url + '&' + urlencode({'attribute': 'people=Alex Lee'})
    assert_results(soup(client, people_url), ids[first])
    assert_results(soup(client, url + '&tags=Botany'), ids[first], tag_only)
    both = soup(client, people_url + '&tags=Botany')
    assert_results(both, ids[first])
    assert both.select_one('#navigator-query input[type=hidden][name=attribute]')['value'] == 'people=Alex Lee'
    assert both.select_one('#navigator-query input[type=hidden][name=tags]')['value'] == 'botany'
    assert_results(soup(client, url + '&' + urlencode({'attribute': 'topics=Conservation'})), ids[first])


@pytest.mark.parametrize('channel_library', ['video'], indirect=True)
def test_video_text_search_finds_eagle_metadata_without_title_or_description_matches(channel_library):
    from src.flowinone.catalog.aliases import AliasService
    from src.flowinone.catalog.classification import ClassificationService, import_metadata

    app, db, ids, _, _, _ = channel_library
    key = 'eagle-general-video'
    expected = ids[key]
    refresh = {'fieldCoverage': {'version': 1, 'statuses': {
        'people': 'found', 'topics': 'found', 'tags': 'found',
    }, 'values': {'people': ['Alex Lee'], 'topics': ['潮間帶調查'], 'tags': ['Botany', '★']}}}
    with db.write_transaction() as conn:
        for source_key in (key, 'eagle-general-image', 'eagle-nsfw-video'):
            import_metadata(conn, ids[source_key], source=f'eagle:{source_key}',
                            description=json.dumps({'metadata': refresh}), url='https://example.test/work')

    aliases = AliasService(db)
    aliases.save('people', 'A. Lee', 'Alex Lee')
    client = app.test_client()
    url = '/navigator/?channel=video&mode=general&source=eagle&'

    def search(term):
        result = soup(client, url + urlencode({'q': term}))
        cards = result.select('[data-navigator-item]')
        assert result.select_one('#navigator-results-heading').get_text(strip=True) == f'{len(cards)} 部影片'
        return [card['data-navigator-item'] for card in cards]

    for term in ('Alex Lee', 'A. Lee', '潮間帶調查', 'botany', '★'):
        assert search(term) == [expected]

    ClassificationService(db).update(expected, {'people': ['Jordan Lee'], 'topics': []})
    assert search('Jordan Lee') == [expected]
    assert not search('A. Lee')
    assert not search('潮間帶調查')


@pytest.mark.parametrize('channel_library', ['video'], indirect=True)
def test_eagle_refresh_metadata_links_and_404_notes_on_video_details(channel_library):
    from src.flowinone.catalog.classification import import_metadata

    app, db, ids, _, _, _ = channel_library
    source_key = 'eagle-general-video'
    item_id = ids[source_key]
    refresh = {'fieldCoverage': {'version': 1, 'statuses': {
        'people': 'found', 'topics': 'found', 'activity': 'found', 'tags': 'found',
    }, 'values': {'people': ['Alex Lee'], 'topics': ['Conservation'],
                  'activity': ['Field work'], 'tags': ['Botany']}}}
    with db.write_transaction() as conn:
        for data in (refresh, {'sourceStatus': 'http_404', 'fieldCoverage': {'version': 1}}):
            import_metadata(conn, item_id, source=f'eagle:{source_key}',
                            description=json.dumps({'metadata': data}), url='https://example.test/work')
    client = app.test_client()
    back = urlencode({'return_to': '/navigator/?channel=video&mode=general&source=eagle&q=Reference&tags=shared'})
    for path in (f'/watch/{item_id}/', f'/EAGLE_video/{source_key}/'):
        detail = soup(client, path + '?' + back)
        assert detail.select_one('.media-reading-actions .favorite-button')['data-favorite-url'] == f'/api/catalog/items/{item_id}/events'
        facts = detail.select_one('.video-metadata > details.media-reading-metadata')
        assert 'Field work' in facts.select_one('dl').get_text()
        assert facts.has_attr('open')
        assert detail.select_one('.video-watch-page')
        for group, label, key, value in (
            ('人物', 'Alex Lee', 'attribute', 'people=Alex Lee'),
            ('題材', 'Conservation', 'attribute', 'topics=Conservation'),
            ('標籤', 'Botany', 'target', None),
        ):
            link = next(node['href'] for node in detail.select(f'[aria-label="{group}"] a') if node.text == label)
            filters = params(link)
            assert filters['channel'] == ['video'] and filters['source'] == ['eagle']
            assert filters['mode'] == ['general'] and not {'q', 'tags'} & filters.keys()
            assert filters[key] == [value] if value else filters[key][0].startswith('tag:')
            cards = soup(client, link).select('[data-navigator-item]')
            assert [card['data-navigator-item'] for card in cards] == [item_id]
        note = next(link['href'] for link in detail.select('a') if link.text == '查看收藏紀錄')
        assert urlsplit(note).fragment == 'eagle-refresh-notes'
        record = soup(client, note).select_one('#eagle-refresh-notes')
        assert '原站回傳 404' in record.get_text()
        assert json.loads(record.pre.text)['metadata']['sourceStatus'] == 'http_404'


@pytest.mark.parametrize('channel', ['video', 'album'])
def test_channel_is_fixed_and_existing_query_signatures_are_compatible(channel):
    assert CatalogQuery.create(channel=channel, media='image').media == channel
    assert 'channel' not in CatalogQuery.create().public_dict()
    assert CatalogQuery.create(channel=channel).signature() != CatalogQuery.create(media=channel).signature()
    with pytest.raises(ValueError):
        CatalogQuery.create(channel='invalid')


@pytest.mark.parametrize('separator', ['-', '--', '_'])
def test_channel_title_search_ignores_standalone_separators(channel_library, separator):
    _app, db, _ids, _resources, _library, channel = channel_library
    expected = set()
    sync = CatalogSyncService(db)
    with db.write_transaction() as conn:
        for source in ('local', 'eagle', 'bookmarks', 'resources'):
            key = f'separated-title-{source}-{channel}'
            native_album = channel == 'album' and source in ('local', 'eagle')
            expected.add(sync._upsert(
                conn, identity_key=key, source_kind=source, source_key=key,
                item_type=channel if source in ('local', 'eagle') else 'web_page',
                title='前綴測試作品 | 範例收藏' if native_album else '測試作品 - 範例收藏',
                original_url=(f'https://www.youtube.com/watch?v={key}' if channel == 'video' else
                              f'https://gallery.example/albums/{key}'),
                detail_uri=f'/resources/{key}/', tags=(('general', source),), metadata={},
            ))
    catalog = CatalogService(db)
    result = catalog.list(CatalogQuery.create(channel=channel, q=f'測試作品 {separator} 範例收藏'))
    assert {item['id'] for item in result['items']} == expected
    assert result['total_estimate'] == 4
    assert not catalog.list(CatalogQuery.create(channel=channel, q='- -- _'))['items']


@pytest.mark.parametrize('mode', ['general', 'nsfw'])
def test_channel_filters_four_sources_before_paging_facets_and_recommendations(channel_library, mode):
    app, db, ids, _, _, channel = channel_library
    client = app.test_client()
    expected = {ids[f'{source}-{mode}-{channel}'] for source in ('local', 'eagle', 'bookmarks', 'resources')}
    if mode == 'general':
        expected.add(ids[f'bookmarks-music-{channel}'])
    found, cursor = [], ''
    while True:
        response = client.get('/api/catalog/items', query_string={'channel': channel, 'mode': mode, 'media': 'image', 'limit': 1, 'cursor': cursor})
        assert response.status_code == 200
        payload = response.json
        assert payload['total_estimate'] == len(expected)
        assert payload['query']['channel'] == channel and payload['query']['media'] == channel
        assert sum(payload['facets']['types'].values()) == len(expected)
        assert {tag['name'] for tag in payload['facets']['tags']} <= {mode, 'shared', 'channel-topic'} | ({'music','音樂','folder:Watch','folder:Bookmarks Bar','folder:music'} if mode=='general' else set())
        assert payload['facets']['sources'] == dict(local=1, eagle=1, bookmarks=len(expected)-3, resources=1)
        found.extend(item['id'] for item in payload['items'])
        cursor = payload['next_cursor']
        if not cursor:
            break
    assert set(found) == expected and len(found) == len(expected)
    anchor = ids[f'local-{mode}-{channel}']
    related = client.get(f'/api/catalog/items/{anchor}/related?channel={channel}&mode={mode}').json['items']
    assert related and {item['id'] for item in related} <= expected
    assert client.get(f'/api/catalog/items/{ids[f"local-{mode}-image"]}?channel={channel}&mode={mode}').status_code == 404
    # Ordinary Navigator and its media filter keep their existing behavior.
    assert client.get('/api/catalog/items?mode=' + mode).json['total_estimate'] == (20 if mode=='general' else 16)
    assert client.get('/api/catalog/items?media=image&mode=' + mode).json['total_estimate'] == 2


@pytest.mark.parametrize('ui', ['baseline', 'workbench'])
def test_shared_ui_links_counts_reset_and_lazy_folders_stay_in_channel(channel_library, ui):
    app, _, _, _, _, channel = channel_library
    label = CHANNEL_LABELS[channel]
    client = app.test_client()
    page = soup(client, f'/navigator/?channel={channel}&ui={ui}')
    assert [a.text.strip() for a in page.select('.nav-links [aria-current=page]')] == [label]
    assert page.select_one('h1').text == label
    search = page.select_one('#navigator-q')
    assert search['placeholder'] == ('搜尋影片' if channel == 'video' else '搜尋圖集')
    assert page.select_one('label[for=navigator-q]').text == f'搜尋{label}'
    assert not page.select_one('select[name=media]')
    assert page.select_one('input[name=channel]')['value'] == channel
    source_buttons = page.select('.catalog-quick-bar [data-source-shortcut]')
    assert [button.get_text(strip=True) for button in source_buttons] == ['全部來源', *[label for _, label in SOURCE_OPTIONS]]
    assert len(page.select('[data-source-shortcuts]')) == 1
    assert page.select_one('.catalog-tools [data-save-search-open]')
    assert not page.select_one('.browse-controls [data-save-search-open]')
    assert len(page.select('.gallery-results-heading #navigator-sort')) == 1
    assert {card['data-media-category'] for card in page.select('.gallery-card')} == {channel}
    assert not page.select_one('[data-folder-search*="Distractions"]')
    if channel == 'video':
        assert not page.select('.navigator-advanced, .search-syntax, [data-quick-explore], .workbench-sidebar')
        assert [link.text.strip() for link in page.select('.video-filter-bar .catalog-quick-nav a')] == ['全部影片', '未看', '最愛']
        selected = soup(client, '/navigator/?channel=video&favorite=1&duration_max=300')
        assert selected.select_one('#navigator-query input[name=favorite]')['value'] == '1'
        assert selected.select_one('#navigator-query input[name=duration_max]')['value'] == '300.0'
        reset = selected.select_one('.catalog-tools .current-context-controls a')
        assert reset.get_text(strip=True) == '清除條件'
        assert params(reset['href'])['channel'] == ['video']
        assert 'favorite' not in params(reset['href'])
    else:
        assert page.select_one('.navigator-advanced [data-quick-explore] [data-explore-choice]')
        assert not page.select_one('.catalog-result-options[open]')
        assert page.select_one('.album-browse [data-gallery-view=masonry]')
        assert page.select_one('[data-workbench-range=all] small').text == '5'
        assert page.select_one('[data-workbench-range=favorites] small').text == '1'
        assert page.select_one('[data-workbench-range=unviewed] small').text == '4'
        assert {node.text for node in page.select('.workbench-folder-link small')} == {'1','2'}
    for link in page.select('.workbench-library-nav a, .workbench-folder-link, .catalog-quick-nav a, .catalog-explore-link, .catalog-clear, [data-quick-explore] a, [data-command-item][href]'):
        assert params(link['href'])['channel'] == [channel]
    # Reset and each source/folder destination execute the same closed query.
    for link in page.select('.catalog-clear, .workbench-library-nav a, .workbench-folder-link'):
        destination = soup(client, link['href'])
        assert {card['data-media-category'] for card in destination.select('.gallery-card')} <= {channel}
    nodes = client.get(f'/api/workbench/local-folders?root=external&channel={channel}').json['nodes']
    assert [node['name'] for node in nodes] == ['Watch']
    assert params(nodes[0]['url'])['channel'] == [channel]
    ordinary = soup(client, '/navigator/')
    assert ordinary.select_one('select[name=media]')
    assert [a.text.strip() for a in ordinary.select('.nav-links [aria-current=page]')] == ['我的收藏']


def test_previews_readers_and_typed_targets_keep_the_channel_context(channel_library):
    app, db, ids, resources, _, channel = channel_library
    label = CHANNEL_LABELS[channel]
    client = app.test_client()
    root = f'/navigator/?channel={channel}&source=local&source=eagle&source=resources&view=list&shape=square'
    anchor = ids[f'local-general-{channel}']
    preview = client.get(f'/api/catalog/items/{anchor}?channel={channel}').json
    if channel == 'video':
        assert preview['playback_uri']
    for target in preview['browse_targets']:
        assert params(target['url'])['channel'] == [channel]
    paths = [f'/resources/{resources["general"]["id"]}/']
    if channel == 'video':
        paths.extend(['/video/Watch/local-general-video.mp4', '/EAGLE_video/eagle-general-video/'])
    for path in paths:
        page = soup(client, path + '?' + urlencode({'return_to': root}))
        assert page.select_one('.nav-links [aria-current=page]').text == label
        assert page.select_one('#globalSearch')['placeholder'] == f'搜尋{label}'
        assert page.select_one('.search-container input[name=channel]')['value'] == channel
        assert [node['value'] for node in page.select('.search-container input[name=source]')] == ['local', 'eagle', 'resources']
        browse_links = page.select('.navigator-browse-group a, .video-reading-tags a')
        assert browse_links
        for link in browse_links:
            assert params(link['href'])['channel'] == [channel]
        for link in page.select('[data-related-item]'):
            assert params(link['href'])['return_to'] == [root]
            assert link['data-related-item'] in {ids[f'{source}-general-{channel}'] for source in ('eagle', 'local', 'resources')}


def test_saved_search_sessions_source_changes_and_mode_changes_keep_the_channel(channel_library):
    app, db, ids, _, _, channel = channel_library
    label = CHANNEL_LABELS[channel]
    client, service = app.test_client(), CatalogService(db)
    service.save_search('Mixed saved search', CatalogQuery.create().public_dict())
    service.save_session({'query': CatalogQuery.create().public_dict(), 'focused_item_id': ids['local-general-image']})
    channel_query = CatalogQuery.create(channel=channel, mode='general').public_dict()
    service.save_session({'query': channel_query, 'focused_item_id': ids[f'local-general-{channel}']})
    saved = client.post('/api/catalog/saved-searches', json={'label': 'Channel saved search', 'query': channel_query})
    assert saved.status_code == 201
    saved_id = saved.json['id']
    page = soup(client, f'/navigator/views/{saved_id}/')
    assert page.select_one('.nav-links [aria-current=page]').text == label
    page = soup(client, f'/navigator/?channel={channel}')
    assert 'Mixed saved search' not in page.text and 'Channel saved search' in page.text
    sessions = page.select('.navigator-session-card')
    assert sessions and all(params(link['href'])['channel'] == [channel] for link in sessions)
    csrf = page.select_one('#browse-mode-form input[name=csrf_token]')['value']
    changed = client.post('/browse-sources/', data={'csrf_token': csrf, 'source': 'local',
        'return_to': f'/navigator/?channel={channel}&target=eagle_tree:' + 'a'*64 + ':watch&cursor=old'})
    assert changed.status_code == 303
    assert params(changed.location)['channel'] == [channel]
    assert 'target' not in params(changed.location) and 'cursor' not in params(changed.location)
    assert len(soup(client, changed.location).select('.gallery-card')) == 1
    detail_path = ('/video/Watch/local-general-video.mp4' if channel == 'video'
                   else f'/albums/{ids["local-general-album"]}/')
    detail_url = detail_path + '?' + urlencode({'return_to': f'/navigator/?channel={channel}&source=local'})
    changed = client.post('/browse-mode/', data={'csrf_token': csrf, 'mode': 'nsfw', 'scope': 'media', 'return_to': detail_url})
    assert changed.status_code == 303
    assert params(changed.location)['channel'] == [channel] and params(changed.location)['mode'] == ['nsfw']
    assert {card['data-navigator-item'] for card in soup(client, changed.location).select('.gallery-card')} == {ids[f'local-nsfw-{channel}']}


def test_mode_destinations_and_media_scope_have_separate_state(channel_library):
    app, _, ids, resources, _, channel = channel_library
    client = app.test_client()
    client.set_cookie('flowinone_browse_mode', 'music')
    root = f'/navigator/?channel={channel}&q=Reference&source=resources'
    page = soup(client, root)
    assert page.select_one('#media-browse-scope [aria-pressed=true]')['value'] == 'general'
    assert [option['value'] for option in page.select('#media-browse-scope button')] == ['general', 'nsfw']
    csrf = page.select_one('#browse-mode-form input[name=csrf_token]')['value']
    response = client.post('/browse-mode/', data={
        'csrf_token': csrf, 'scope': 'media', 'mode': 'nsfw', 'return_to': root + '&cursor=old',
    })
    assert response.status_code == 303
    assert params(response.location) == {
        'channel': [channel], 'q': ['Reference'], 'source': ['resources'], 'mode': ['nsfw'], 'resume_scroll': ['0'],
    }
    assert not any('flowinone_media_scope=' in value for value in response.headers.getlist('Set-Cookie'))

    page = soup(client, response.location)
    assert {card['data-navigator-item'] for card in page.select('.gallery-card')} == {ids[f'resources-nsfw-{channel}']}
    client.set_cookie('flowinone_media_scope', 'nsfw')
    for mode, label in [('general', 'General'), ('music', 'Music')]:
        entry = page.find('a', string=label)
        fixed = soup(client, entry['href'])
        assert fixed.select_one('.nav-links [aria-current=page]').text == label
        assert fixed.body['data-browse-mode'] == 'general'
        assert not fixed.select_one('#browse-mode, #media-browse-scope')
        assert bool(fixed.select_one('#navigator-browse-scope')) == (mode == 'general')
        source = 'bookmarks' if mode == 'music' else 'local'
        assert ids[f'{source}-{mode}-image'] in {card['data-navigator-item'] for card in fixed.select('.gallery-card')}
        assert fixed.select_one('.catalog-media-select')
        result = client.get(f'/api/catalog/items?channel={mode}&mode=nsfw&media=image&source=local').json
        assert result['query']['mode'] == mode
        expected = set() if mode == 'music' else {ids[f'local-{mode}-image']}
        assert {item['id'] for item in result['items']} == expected
        if mode == 'music':
            detail = client.get(f'/resources/{resources["general"]["id"]}/?' + urlencode({'return_to': entry['href']}))
            # The new Music shortcut is a General bookmark view. Legacy Music URLs
            # still exclude resource-only details.
            assert detail.status_code == 200
            assert client.get(f'/resources/{resources["general"]["id"]}/?mode=music').status_code == 404

    assert soup(client, root).select_one('#media-browse-scope [aria-pressed=true]')['value'] == 'general'
    other_channel = 'album' if channel == 'video' else 'video'
    assert soup(client, f'/navigator/?channel={other_channel}').select_one('#media-browse-scope [aria-pressed=true]')['value'] == 'general'
    assert soup(client, root + '&mode=general').select_one('#media-browse-scope [aria-pressed=true]')['value'] == 'general'
    legacy_music = soup(client, root + '&mode=music')
    assert legacy_music.select_one('.nav-links [aria-current=page]').text == 'Music'
    assert not legacy_music.select(".gallery-card")


@pytest.mark.parametrize('ui,width', [('baseline', 1280), ('workbench', 1440),
                                     ('baseline', 1440), ('workbench', 1280)])
def test_media_scope_and_mode_destinations_on_desktop(channel_library, ui, width):
    import os
    from pathlib import Path
    from threading import Thread
    from werkzeug.serving import make_server

    playwright = pytest.importorskip('playwright.sync_api')
    app, _, ids, _, _, channel = channel_library
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(channel='chrome', headless=True)
            context = browser.new_context(viewport={'width': width, 'height': 900})
            context.set_default_timeout(10000)
            page = context.new_page()
            other = context.new_page()
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            base = f'http://127.0.0.1:{server.server_port}'
            other.on('pageerror', lambda error: errors.append(str(error)))
            other.goto(base + f'/navigator/?channel={channel}&mode=general&source=local&source=resources&limit=1&ui={ui}')
            page.goto(base + f'/navigator/?channel={channel}&ui={ui}')
            picker = page.get_by_role('group', name='範圍', exact=True)
            active = picker.locator('[aria-pressed=true]')
            assert active.get_attribute('value') == 'general'
            assert picker.evaluate('(picker) => picker.closest("form[role=search]").id') == 'navigator-query'
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            page.locator('#navigator-q').fill('Reference')
            with page.expect_navigation():
                page.locator('#navigator-q').press('Enter')
            with page.expect_navigation():
                picker.get_by_role('button', name='NSFW', exact=True).press('Enter')
            assert active.get_attribute('value') == 'nsfw'
            assert page.locator('#navigator-q').input_value() == 'Reference'
            assert page.locator(f'[data-navigator-item="{ids[f"local-nsfw-{channel}"]}"]').count() == 1

            def check_other():
                args = params(other.url)
                assert args['mode'] == ['general'] and set(args['source']) == {'local', 'resources'}
                assert other.locator('#media-browse-scope [aria-pressed=true]').get_attribute('value') == 'general'
                visible_ids = other.locator('[data-navigator-item]').evaluate_all(
                    '(cards) => cards.map(card => card.dataset.navigatorItem)')
                assert visible_ids and set(visible_ids) <= {
                    ids[f'local-general-{channel}'], ids[f'resources-general-{channel}'],
                }

            other.bring_to_front()
            other.reload()
            check_other()
            other.locator('#navigator-q').fill('Reference')
            with other.expect_navigation():
                other.locator('#navigator-q').press('Enter')
            check_other()
            first = other.locator('[data-navigator-item]').first.get_attribute('data-navigator-item')
            following = other.locator('[data-browse-next]').get_attribute('href')
            other.goto(base + following)
            check_other()
            assert other.locator('[data-navigator-item]').first.get_attribute('data-navigator-item') != first
            other.go_back()
            check_other()
            other.go_forward()
            check_other()
            assert 'cursor=' in other.url
            page.bring_to_front()
            page.reload()
            assert active.get_attribute('value') == 'nsfw'

            nav = page.get_by_role('navigation', name='主要導覽').locator('.nav-links')
            nav.get_by_role('link', name='Music', exact=True).click()
            assert page.locator('.nav-links [aria-current=page]').inner_text() == 'Music'
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            nav.get_by_role('link', name='General', exact=True).click()
            assert page.locator('.nav-links [aria-current=page]').inner_text() == 'General'
            nav.get_by_role('link', name=CHANNEL_LABELS[channel], exact=True).click()
            assert params(page.url)['mode'] == ['nsfw']
            if channel == 'album':
                assert active.count() == 0
            else:
                assert active.get_attribute('value') == 'nsfw'
            assert not errors
            if location := os.environ.get('FLOWINONE_REVIEW_DIR'):
                page.screenshot(path=str(Path(location) / f'scope-{channel}-{ui}-{width}.png'))
            browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=3)


def test_channel_empty_results_and_invalid_channels_do_not_widen_scope(channel_library):
    app, _, _, _, _, channel = channel_library
    label = CHANNEL_LABELS[channel]
    client = app.test_client()
    page = soup(client, f'/navigator/?channel={channel}&q=missing')
    assert not page.select('.gallery-card')
    assert page.select_one('.gallery-empty h3').text == f'目前沒有符合的{label}'
    assert params(page.select_one('.gallery-empty a')['href'])['channel'] == [channel]
    assert client.get('/navigator/?channel=invalid').status_code == 400
    assert client.get('/api/catalog/items?channel=invalid').status_code == 400
    management = soup(client, '/resources/?' + urlencode({'return_to': '/navigator/?channel=video'}))
    assert management.select_one('a.app-settings[aria-current=page]')['aria-label'] == '設定與管理'


@pytest.mark.parametrize("channel_library", ["video"], indirect=True)
def test_video_channel_cards_share_watch_page_and_keep_the_original_return(channel_library):
    app, db, ids, _, _, _ = channel_library
    client = app.test_client()
    source = '/navigator/?channel=video&view=list&shape=square&ui=workbench'
    page = soup(client, source)
    cards = page.select('.gallery-card')
    assert len(cards) == 5
    for card in cards:
        item_id = card['data-navigator-item']
        cover = card.select_one('.gallery-card-media')
        assert cover['href'] == card.select_one('h3 a')['href']
        assert urlsplit(cover['href']).path == f'/watch/{item_id}/'
        back = params(cover['href'])['return_to'][0]
        assert params(back) == {**params(source), 'mode': ['general']}
        assert urlsplit(back).fragment == f'item-{item_id}'
        assert card.select_one('[data-video-duration]').text == '1:00'
        assert cover.has_attr('data-video-preview-src') == (card['data-card-source'] in {'local', 'eagle'})
        watch = soup(client, cover['href'])
        assert watch.select_one('.video-watch-back')['href'] == back
        assert watch.select_one('html')['data-ui'] == 'workbench'
        assert watch.select_one('.nav-links [aria-current=page]').text == '影片'
        assert not watch.select_one('.search-syntax')
        assert all(urlsplit(a['href']).path.startswith('/watch/') for a in watch.select('[data-related-item]'))
        assert bool(watch.select_one('.video-watch-stage video')) == (card['data-card-source'] in {'local', 'eagle'})
    mixed = soup(client, '/navigator/?scope=all&media=video&mode=general')
    assert {urlsplit(cover['href']).path for cover in mixed.select('.gallery-card-media')} == {
        f'/watch/{ids[f"{source}-general-video"]}/' for source in ('local', 'eagle', 'bookmarks', 'resources')
    } | {f'/watch/{ids["bookmarks-music-video"]}/'}
    assert client.get(f'/watch/{ids["local-nsfw-video"]}/').status_code == 200
    assert client.get(f'/watch/{ids["local-general-image"]}/').status_code == 404

    item_id = CatalogSyncService(db)._url_identity('https://www.youtube.com/watch?v=M7lc1UVf-VE')[0]
    with db.write_transaction() as conn:
        item_id = CatalogSyncService(db)._upsert(conn, identity_key=item_id, source_kind='bookmarks',
            source_key='official-youtube-demo', item_type='bookmark', title='YouTube demo',
            original_url='https://www.youtube.com/watch?v=M7lc1UVf-VE')
    watch = soup(client, f'/watch/{item_id}/')
    assert watch.select_one('[data-video-embed]')['data-video-embed'] == 'https://www.youtube-nocookie.com/embed/M7lc1UVf-VE'
    assert watch.select_one('.media-reading-actions a')['href'].startswith('https://www.youtube.com/watch?')
    assert watch.select_one('iframe') is None


@pytest.mark.parametrize('channel_library', ['video'], indirect=True)
def test_video_bookmark_folder_can_restore_its_source(channel_library):
    app, _, ids, _, _, _ = channel_library
    client = app.test_client()
    page = soup(client, '/navigator/?channel=video&source=local&folder=Bookmarks+Bar+%2F+Watch')
    form = page.select_one('.gallery-empty form')
    fields = {field['name']: field['value'] for field in form.select('input, button[type=submit]')}
    response = client.post(form['action'], data=fields)
    assert response.status_code == 303
    assert set(params(response.location)['source']) == {'bookmarks', 'local'}
    restored = soup(client, response.location)
    assert restored.select_one(f'[data-navigator-item="{ids["bookmarks-general-video"]}"]')


@pytest.mark.parametrize('channel_library', ['video'], indirect=True)
def test_eagle_video_alias_keeps_origin_scope_and_uses_watch_ranking(channel_library):
    app, database, _, _, _, _ = channel_library
    sync = CatalogSyncService(database)

    def add(conn, key, domain, *, source='eagle', mode='nsfw', kind='video'):
        return sync._upsert(
            conn, identity_key=key, source_kind=source, source_key=key, item_type=kind,
            title=f'Field recording {key}', original_url=f'https://{domain}/v/{key}',
            detail_uri=f'/EAGLE_video/{key}/', tags=[(mode, source), ('Field observation', 'user')],
        )

    with database.write_transaction() as conn:
        anchor = add(conn, 'anchor', 'example.test')
        match = add(conn, 'match', 'example.test')
        add(conn, 'wrong-site', 'different.test')
        add(conn, 'wrong-source', 'example.test', source='local')
        add(conn, 'wrong-mode', 'example.test', mode='general')
        add(conn, 'wrong-media', 'example.test', kind='image')

    client = app.test_client()
    original = ('/navigator/?scope=all&mode=nsfw&source=eagle&site_domain=example.test'
                f'&sort=recently_added&limit=48#item-{anchor}')
    args = urlencode({'return_to': original})
    for path in ('/EAGLE_video/anchor/', f'/watch/{anchor}/'):
        page = soup(client, f'{path}?{args}')
        assert page.select_one('[data-video-watch]')['data-video-watch'] == anchor
        assert page.select_one('.video-watch-back')['href'] == original
        assert page.select_one('.video-watch-layout > .video-watch-sidebar a[rel="next"], '
                               '.video-watch-layout > .video-watch-sidebar a[rel="prev"]')
        cards = page.select('.media-reading-content #related [data-related-item]')
        assert [card['data-related-item'] for card in cards] == [match]
        assert cards[0]['data-recommendation-token']
        assert urlsplit(cards[0]['href']).path == f'/watch/{match}/'
        assert params(cards[0]['href']) == {'mode': ['nsfw'], 'return_to': [original],
                                            'rec': [cards[0]['data-recommendation-token']]}


@pytest.mark.parametrize('channel_library', ['video'], indirect=True)
def test_single_readers_ignore_list_mode(channel_library, monkeypatch):
    app, _, ids, *_ = channel_library
    from src.flowinone.web import eagle
    monkeypatch.setattr(eagle, 'get_eagle_image_details', eagle.get_eagle_video_details)
    client = app.test_client()
    for kind, route, selector in [('image', 'view', '[data-image-viewer]'), ('video', 'watch', '.video-watch-stage')]:
        key = f'eagle-nsfw-{kind}'
        for suffix in ('', '?mode=general', '?mode=music', '?mode=unknown'):
            for path in (f'/EAGLE_{kind}/{key}/', f'/{route}/{ids[key]}/'):
                reader = soup(client, path + suffix).select_one(selector)
                assert reader
                if kind == 'video':
                    progress = json.loads(reader['data-video-reader'])
                    assert progress['query']['mode'] == 'nsfw'
                    assert progress['context']['mode'] == 'nsfw'
        assert client.get(f'/api/catalog/items/{ids[key]}?mode=general').status_code == 404
    saved = client.post(progress['progress_url'], json={
        'query': progress['query'], 'context': progress['context'], 'position': 15, 'duration': 60,
    })
    assert saved.status_code == 200
    assert saved.json['progress']['position'] == 15
    assert client.get(f'/view/{ids["eagle-nsfw-video"]}/').status_code == 404
    assert client.get(f'/view/{ids["eagle-nsfw-image"]}/?source=local').status_code == 404
