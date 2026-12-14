"""Both media channels share the same closed Navigator browse contract."""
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


@pytest.fixture(params=['video', 'album'])
def channel_library(tmp_path, monkeypatch, request):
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
    monkeypatch.setattr('src.flowinone.web.common.compute_feature_flags', lambda: {
        'eagle': True, 'chrome': False, 'youtube': False, 'db': True,
    })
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
    db = get_resource_database(tmp_path / 'videos.db')
    resources = {}
    for mode in ('non-h', 'h', 'music'):
        url = (f'https://www.youtube.com/watch?v=resources-{mode}' if channel == 'video' else
               f'https://gallery.example/albums/resources-{mode}')
        resources[mode] = ResourceService(db, link_thumbnail_cache=False).create_url(
            url, title=f'Reference resources-{mode}', enqueue=False,
        )['resource']
    ids, sync = {}, CatalogSyncService(db)
    with db.write_transaction() as conn:
        for mode in ('non-h', 'h', 'music'):
            for source in ('local', 'eagle', 'bookmarks', 'resources'):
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
                        metadata={'folder_path': f'Bookmarks Bar / {folder}', 'folders': [folder.lower()]},
                        thumbnail_ref='/static/collection_non_h.svg', duration_seconds=60)
    catalog = CatalogService(db)
    for key, item_id in ids.items():
        if key.startswith('local-'):
            catalog.record_event(item_id, 'favorite')
    catalog.record_event(ids[f'local-non-h-{channel}'], 'view')

    def loader(key, *args):
        return ({'name': 'Reference video', 'tags': ['shared']},
                {'name': 'Reference video', 'relative_path': key, 'source_url': '/static/default_thumbnail.svg',
                 'thumbnail_route': '/static/collection_non_h.svg', 'mime_type': 'video/mp4'})
    monkeypatch.setattr('src.flowinone.web.media.get_video_details', loader)
    monkeypatch.setattr('src.flowinone.web.eagle.get_eagle_video_details', loader)
    return app, db, ids, resources, library, channel


def soup(client, url):
    response = client.get(url, follow_redirects=True)
    assert response.status_code == 200
    return BeautifulSoup(response.data, 'html.parser')


def params(url):
    return parse_qs(urlsplit(url).query)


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
                detail_uri=f'/resources/{key}/', tags=(('non-h', source),), metadata={},
            ))
    catalog = CatalogService(db)
    result = catalog.list(CatalogQuery.create(channel=channel, q=f'測試作品 {separator} 範例收藏'))
    assert {item['id'] for item in result['items']} == expected
    assert result['total_estimate'] == 4
    assert not catalog.list(CatalogQuery.create(channel=channel, q='- -- _'))['items']


@pytest.mark.parametrize('mode', ['non-h', 'h', 'music'])
def test_channel_filters_four_sources_before_paging_facets_and_recommendations(channel_library, mode):
    app, db, ids, _, _, channel = channel_library
    client = app.test_client()
    client.set_cookie('flowinone_browse_mode', mode)
    expected = {ids[f'{source}-{mode}-{channel}'] for source in ('local', 'eagle', 'bookmarks', 'resources')}
    found, cursor = [], ''
    while True:
        response = client.get('/api/catalog/items', query_string={'channel': channel, 'media': 'image', 'limit': 1, 'cursor': cursor})
        assert response.status_code == 200
        payload = response.json
        assert payload['total_estimate'] == 4
        assert payload['query']['channel'] == channel and payload['query']['media'] == channel
        assert sum(payload['facets']['types'].values()) == 4
        assert {tag['name'] for tag in payload['facets']['tags']} <= {mode, 'shared', 'channel-topic'}
        assert payload['facets']['sources'] == dict(local=1, eagle=1, bookmarks=1, resources=1)
        found.extend(item['id'] for item in payload['items'])
        cursor = payload['next_cursor']
        if not cursor:
            break
    assert set(found) == expected and len(found) == 4
    anchor = ids[f'local-{mode}-{channel}']
    related = client.get(f'/api/catalog/items/{anchor}/related?channel={channel}').json['items']
    assert related and {item['id'] for item in related} <= expected
    assert client.get(f'/api/catalog/items/{ids[f"local-{mode}-image"]}?channel={channel}').status_code == 404
    # Ordinary Navigator and its media filter keep their existing behavior.
    assert client.get('/api/catalog/items').json['total_estimate'] == 16
    assert client.get('/api/catalog/items?media=image').json['total_estimate'] == 2


@pytest.mark.parametrize('ui', ['baseline', 'workbench'])
def test_shared_ui_links_counts_reset_and_lazy_folders_stay_in_channel(channel_library, ui):
    app, _, _, _, _, channel = channel_library
    label = CHANNEL_LABELS[channel]
    client = app.test_client()
    page = soup(client, f'/navigator/?channel={channel}&ui={ui}')
    assert [a.text.strip() for a in page.select('.nav-links [aria-current=page]')] == [label]
    assert page.select_one('h1').text == label
    assert page.select_one('#navigator-q')['placeholder'] == f'搜尋{label}標題、標籤或內容'
    assert not page.select_one('select[name=media]')
    assert page.select_one('input[name=channel]')['value'] == channel
    assert {card['data-media-category'] for card in page.select('.gallery-card')} == {channel}
    assert not page.select_one('[data-folder-search*="Distractions"]')
    for link in page.select('.workbench-library-nav a, .workbench-folder-link, .catalog-quick-nav a, .catalog-explore-link, .catalog-clear, .catalog-home-topics a, [data-command-item][href]'):
        assert params(link['href'])['channel'] == [channel]
    assert page.select_one('[data-workbench-range=all] small').text == '4'
    assert page.select_one('[data-workbench-range=favorites] small').text == '1'
    assert page.select_one('[data-workbench-range=unviewed] small').text == '3'
    assert {node.text for node in page.select('.workbench-folder-link small')} == {'1'}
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
    anchor = ids[f'local-non-h-{channel}']
    preview = client.get(f'/api/catalog/items/{anchor}?channel={channel}').json
    if channel == 'video':
        assert preview['playback_uri']
    for target in preview['browse_targets']:
        assert params(target['url'])['channel'] == [channel]
    paths = [f'/resources/{resources["non-h"]["id"]}/']
    if channel == 'video':
        paths.extend(['/video/Watch/local-non-h-video.mp4', '/EAGLE_video/eagle-non-h-video/'])
    for path in paths:
        page = soup(client, path + '?' + urlencode({'return_to': root}))
        assert page.select_one('.nav-links [aria-current=page]').text == label
        assert page.select_one('#globalSearch')['placeholder'] == f'搜尋{label}'
        assert page.select_one('.search-container input[name=channel]')['value'] == channel
        assert [node['value'] for node in page.select('.search-container input[name=source]')] == ['local', 'eagle', 'resources']
        assert page.select('.navigator-browse-group a')
        for link in page.select('.navigator-browse-group a'):
            assert params(link['href'])['channel'] == [channel]
        for link in page.select('[data-related-item]'):
            assert params(link['href'])['return_to'] == [root]
            assert link['data-related-item'] in {ids[f'{source}-non-h-{channel}'] for source in ('eagle', 'local', 'resources')}


def test_saved_search_sessions_source_changes_and_mode_changes_keep_the_channel(channel_library):
    app, db, ids, _, _, channel = channel_library
    label = CHANNEL_LABELS[channel]
    client, service = app.test_client(), CatalogService(db)
    service.save_search('Mixed saved search', CatalogQuery.create().public_dict())
    service.save_session({'query': CatalogQuery.create().public_dict(), 'focused_item_id': ids['local-non-h-image']})
    channel_query = CatalogQuery.create(channel=channel, mode='non-h').public_dict()
    service.save_session({'query': channel_query, 'focused_item_id': ids[f'local-non-h-{channel}']})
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
    detail_url = '/video/Watch/local-non-h-video.mp4?' + urlencode({'return_to': f'/navigator/?channel={channel}'})
    changed = client.post('/browse-mode/', data={'csrf_token': csrf, 'mode': 'h', 'return_to': detail_url})
    assert changed.status_code == 303
    assert params(changed.location)['channel'] == [channel] and params(changed.location)['mode'] == ['h']
    assert {card['data-navigator-item'] for card in soup(client, changed.location).select('.gallery-card')} == {ids[f'local-h-{channel}']}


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
    assert [a.text.strip() for a in management.select('.nav-links [aria-current=page]')] == ['管理收藏']
