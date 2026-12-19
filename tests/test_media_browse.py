"""Media categories filter the entire query; thumbnail shapes never filter data."""

from urllib.parse import parse_qs, urlsplit

import pytest
from card_menu_checks import check_card_menu
from bs4 import BeautifulSoup
from sqlalchemy import text

from run import create_app
from src.flowinone.catalog.browse import CatalogService
from src.flowinone.catalog.media import escape_media_url_path, media_category, media_category_sql
from src.flowinone.catalog.query import CatalogQuery
from src.flowinone.catalog.sync import CatalogSyncService
from src.flowinone.resource_library.database import get_resource_database
from src.flowinone.web.ui import render_source_browse


@pytest.fixture
def media_rules(tmp_path, monkeypatch):
    from src.file_handler.thumbnails import extensions

    provider = tmp_path / 'media_provider.py'
    provider.write_text('''
def media_url_rules():
    return {
        "video": (("video.example", "/%/video/%"), ("clips.example", "/video.%")),
        "album": (("gallery.example", "/photos-%aid-%.html%"),
                  ("gallery.example", "/albums-index%aid-%.html%"),
                  ("photos.example", "/zh-hant/article/%")),
    }
''', encoding='utf-8')
    monkeypatch.setenv(extensions.LOCAL_PROVIDER_ENV, str(provider))
    return provider


@pytest.fixture
def media_app(tmp_path, monkeypatch, automatic_local, media_rules):
    monkeypatch.setattr('src.flowinone.web.common.compute_feature_flags', lambda: {
        'eagle': False, 'chrome': False, 'youtube': False, 'db': False,
    })
    app = create_app({
        'TESTING': True, 'FLOWINONE_RESOURCE_DB_PATH': str(tmp_path / 'media.db'),
        'FLOWINONE_CATALOG_SYNC_INLINE': False, 'FLOWINONE_RESOURCE_LINK_THUMBNAILS': False,
    })
    database = get_resource_database(tmp_path / 'media.db')
    sync = CatalogSyncService(database)
    with database.write_transaction() as conn:
        for index, (kind, url) in enumerate([
            ('video', ''), ('web_page', 'https://www.youtube.com/watch?v=demo'),
            ('web_page', 'https://video.example/demo/video/example'),
            ('image', ''), ('image', ''),
            ('web_page', 'https://gallery.example/photos-slide-aid-123.html'),
            ('article', 'https://photos.example/zh-hant/article/123/'),
            ('web_page', 'https://gallery.example/albums.html'),
            ('article', 'https://example.com/reference'),
        ]):
            sync._upsert(conn, identity_key=f'test:{index}', source_kind='local', source_key=str(index),
                         item_type=kind, title=f'Reference {index}', original_url=url or None,
                         detail_uri=f'/image/reference-{index}.jpg?src=internal', tags=(('design', 'manual'),))
    return app, CatalogService(database)


@pytest.mark.parametrize('kind,url,expected', [
    ('image', '', 'image'), ('video', '', 'video'), ('comic', '', 'album'),
    ('article', 'https://gallery.example/photos-slide-aid-123.html', 'album'),
    ('bookmark', 'https://gallery.example/albums-index-page-1-aid-123.html', 'album'),
    ('web_page', 'http://photos.example/zh-hant/article/123/', 'album'),
    ('web_page', 'https://clips.example/video.demo/example', 'video'),
    ('web_page', 'https://video.example/demo/video/example', 'video'),
    ('article', 'https://www.youtube.com/watch?feature=share&v=demo', 'video'),
    ('web_page', 'https://youtu.be/demo?t=1', 'video'),
    ('web_page', 'https://www.youtube.com/shorts/demo', 'video'),
    ('web_page', 'https://www.youtube.com/watch?list=demo', 'page'),
    ('web_page', 'https://gallery.example/albums.html', 'page'),
    ('web_page', 'https://photos.example/zh-hant/topic/example/', 'page'),
    ('web_page', 'https://video.example/', 'page'),
    ('web_page', 'https://clips.example/', 'page'),
    ('web_page', 'https://gallery.example.evil.example/photos-slide-aid-123.html', 'page'),
    ('web_page', 'https://example.com/https://gallery.example/photos-slide-aid-123.html', 'page'),
    ('web_page', 'https://www.youtube.com@evil.example/watch?v=demo', 'page'),
])
def test_url_rules_agree_between_sql_and_cards(media_app, kind, url, expected):
    _, service = media_app
    with service.database.engine.connect() as conn:
        result = conn.execute(text(f'SELECT {media_category_sql()} FROM (SELECT :kind AS item_type, :url AS original_url) i'),
                              {'kind': kind, 'url': url}).scalar()
    assert result == media_category(kind, url) == expected


def test_without_local_rules_only_generic_categories_apply():
    import sqlite3

    with sqlite3.connect(':memory:') as conn:
        for kind, url, expected in [
            ('web_page', 'https://video.example/demo/video/example', 'page'),
            ('article', 'https://gallery.example/photos-slide-aid-123.html', 'page'),
            ('web_page', 'https://www.youtube.com/watch?v=demo', 'video'),
            ('comic', 'https://example.com/gallery', 'album'),
        ]:
            result = conn.execute(f'SELECT {media_category_sql()} FROM (SELECT ? AS item_type, ? AS original_url) i',
                                  (kind, url)).fetchone()[0]
            assert result == media_category(kind, url) == expected


def test_local_image_rules_escape_quotes_in_sql_and_keep_host_boundaries(monkeypatch):
    import sqlite3
    from types import SimpleNamespace
    from src.file_handler.thumbnails import extensions

    monkeypatch.setattr(extensions, 'load_local_provider', lambda: SimpleNamespace(
        media_url_rules=lambda: {'image': (("images.example", "/it's_%"),)}))
    with sqlite3.connect(':memory:') as conn:
        for url, expected in [("https://images.example/it's_demo", 'image'),
                              ("https://images.example.evil.example/it's_demo", 'page'),
                              ("https://images.example@evil.example/it's_demo", 'page')]:
            result = conn.execute(f'SELECT {media_category_sql()} FROM (SELECT ? AS item_type, ? AS original_url) i',
                                  ('web_page', url)).fetchone()[0]
            assert result == media_category('web_page', url) == expected


@pytest.mark.parametrize('url,expected', [
    ('https://clips.example/v/123.html', 'video'),
    ('http://clips.example/v/123/example/', 'video'),
    ('https://cn.clips.example/view?clip=123', 'video'),
    ('https://cn.clips.example/view?feature=share&clip=123', 'video'),
    ('https://cn.clips.example/view?clip=123&feature=share', 'video'),
    ('https://photos.example/galleries/example-123/', 'album'),
    ('https://photos.example/albums/123/example/', 'album'),
    ('https://clips.example/', 'page'),
    ('https://clips.example/v/', 'page'),
    ('https://cn.clips.example/view?clip=', 'page'),
    ('https://cn.clips.example/view?feature=share', 'page'),
    ('https://cn.clips.example/search?clip=123', 'page'),
    ('https://clips.example/123/playlist/example', 'page'),
    ('https://photos.example/galleries/', 'page'),
    ('https://photos.example/models/example', 'page'),
    ('https://photos.example/tags/example', 'page'),
    ('https://photos.example/search?q=gallery', 'page'),
    ('https://unlisted.photos.example/galleries/example', 'page'),
    ('https://photos.example.evil.example/galleries/example', 'page'),
    ('https://photos.example@evil.example/galleries/example', 'page'),
    ('https://other.example/?url=https://photos.example/galleries/example', 'page'),
])
def test_local_content_rule_families_keep_exact_hosts_and_listing_boundaries(monkeypatch, url, expected):
    import sqlite3
    from types import SimpleNamespace
    from src.file_handler.thumbnails import extensions

    monkeypatch.setattr(extensions, 'load_local_provider', lambda: SimpleNamespace(media_url_rules=lambda: {
        'video': (('clips.example', '/v/_%.html%'), ('clips.example', '/v/_%/_%'),
                  ('cn.clips.example', '/view?clip=_%'), ('cn.clips.example', '/view?%&clip=_%')),
        'album': (('photos.example', '/galleries/_%'), ('photos.example', '/albums/_%')),
    }))
    with sqlite3.connect(':memory:') as conn:
        actual = conn.execute(f'SELECT {media_category_sql()} FROM (SELECT ? item_type,? original_url) i',
                              ('web_page', url)).fetchone()[0]
    assert actual == media_category('web_page', url) == expected
    # A source-owned image/video keeps its native category even with a content URL.
    assert media_category('image', url) == 'image'
    assert media_category('video', url) == 'video'


def test_local_content_rules_reuse_existing_items_and_favorites_without_source_rewrites(media_app):
    _app, service = media_app
    sync = CatalogSyncService(service.database)
    with service.database.write_transaction() as conn:
        item_id = sync._upsert(conn, identity_key='existing-url-item', source_kind='bookmarks',
            source_key='original-node', item_type='web_page', title='Existing collection',
            original_url='https://gallery.example/photos-slide-aid-123.html',
            detail_uri='https://gallery.example/photos-slide-aid-123.html')
    service.record_event(item_id, 'favorite')
    query = CatalogQuery.create(channel='album', sources=['bookmarks'], favorite=True, limit=1)
    result = service.list(query)
    assert result['total_estimate'] == 1
    assert [item['id'] for item in result['items']] == [item_id]
    assert result['items'][0]['media_category'] == 'album'
    assert service.matching_ids(query, [item_id]) == {item_id}
    with service.database.engine.connect() as conn:
        item = conn.execute(text('SELECT title,item_type,original_url FROM catalog_items WHERE id=:id'),
                            {'id': item_id}).mappings().one()
        origin = conn.execute(text('SELECT source_key,source_kind FROM catalog_origins WHERE catalog_item_id=:id'),
                              {'id': item_id}).mappings().one()
    assert dict(item) == {'title':'Existing collection', 'item_type':'web_page',
                          'original_url':'https://gallery.example/photos-slide-aid-123.html'}
    assert dict(origin) == {'source_key':'original-node', 'source_kind':'bookmarks'}


@pytest.mark.parametrize('path,expected', [
    ('/verified_name%25.html', 'video'),
    ('/verifiedXname%25.html', 'page'),
    ('/verified_nameABC25.html', 'page'),
    ('/verified_name%25.html?extra=1', 'page'),
    ('/clips/_example', 'video'),
    ('/clips/aexample', 'page'),
    ('/photos/prefix_literal', 'album'),
    ('/photos/prefixXliteral', 'page'),
    (r'/path\literal', 'video'),
    ('/pathXliteral', 'page'),
    ('/dangling', 'page'),
])
def test_verified_literal_urls_and_wildcard_rules_agree_with_sql(monkeypatch, path, expected):
    import sqlite3
    from types import SimpleNamespace
    from src.file_handler.thumbnails import extensions

    rules = {
        'video': (('clips.example', escape_media_url_path('/verified_name%25.html')),
                  ('clips.example', r'/clips/\_%'),
                  ('clips.example', escape_media_url_path(r'/path\literal')),
                  ('clips.example', '/dangling\\')),
        'album': (('clips.example', r'/photos/%\_literal'),),
    }
    monkeypatch.setattr(extensions, 'load_local_provider', lambda: SimpleNamespace(media_url_rules=lambda: rules))
    url = 'https://clips.example' + path
    with sqlite3.connect(':memory:') as conn:
        category = conn.execute(f'SELECT {media_category_sql()} FROM (SELECT ? item_type,? original_url) i',
                                ('web_page', url)).fetchone()[0]
    assert category == media_category('web_page', url) == expected


def test_media_pagination_related_and_cached_counts_use_the_full_filter(media_app):
    _, service = media_app
    all_ids = [item['id'] for item in service.list(CatalogQuery.create())['items']]
    for media, count in [('video', 3), ('image', 2), ('album', 2), ('page', 2)]:
        base = dict(q='Reference', sources=['local'], tags=['design'], sort='title', media=media, limit=1)
        first = service.list(CatalogQuery.create(**base))
        assert first['total_estimate'] == count
        found = []
        page = first
        while True:
            found.extend(page['items'])
            assert all(item['media_category'] == media for item in page['items'])
            if not page['next_cursor']:
                break
            page = service.list(CatalogQuery.create(**{**base, 'cursor': page['next_cursor']}))
        assert len({item['id'] for item in found}) == count
        assert service.matching_ids(CatalogQuery.create(**base), all_ids) == {item['id'] for item in found}
    assert CatalogQuery.create(media='invalid').public_dict() == CatalogQuery.create().public_dict()
    assert CatalogQuery.create(media='video').signature() != CatalogQuery.create(media='image').signature()


def test_api_saved_conditions_and_preview_recommendations_keep_media(media_app):
    app, service = media_app
    client = app.test_client()
    payload = client.get('/api/catalog/items?media=album&source=local').get_json()
    assert payload['total_estimate'] == 2
    assert payload['query']['media'] == 'album'
    saved = service.save_search('圖集', CatalogQuery.create(media='album', sources=['local']).public_dict())
    response = client.get(f"/navigator/views/{saved['id']}/?shape=portrait&ui=curator")
    assert parse_qs(urlsplit(response.location).query)['media'] == ['album']
    assert parse_qs(urlsplit(response.location).query)['shape'] == ['portrait']
    related = client.get(f"/api/catalog/items/{payload['items'][0]['id']}/related?media=album&source=local")
    assert related.status_code == 200
    expected = {item['id'] for item in payload['items']}
    assert all(item['id'] in expected for item in related.get_json()['items'])


@pytest.mark.parametrize('ui', ['baseline', 'workbench'])
def test_shared_browse_ui_keeps_filters_paging_and_shape_without_filtering_data(media_app, ui):
    app, _ = media_app
    client = app.test_client()
    path = f'/navigator/?q=Reference&source=local&tags=design&media=video&shape=portrait&limit=1&ui={ui}'
    page = BeautifulSoup(client.get(path).data, 'html.parser')
    assert page.select_one('select[name="media"] option[value="video"][selected]')
    assert page.select_one('[data-gallery-shape="portrait"][data-media-scope="video"]')
    assert page.select_one('[data-media-category="video"]')
    assert page.select_one('.navigator-advanced #navigator-type')
    next_url = page.select_one('[data-browse-link]')['href']
    params = parse_qs(urlsplit(next_url).query)
    for key, value in [('media', 'video'), ('shape', 'portrait'), ('source', 'local'), ('tags', 'design'), ('ui', ui)]:
        assert params[key] == [value]
    second = BeautifulSoup(client.get(next_url).data, 'html.parser')
    last = BeautifulSoup(client.get(second.select_one('[data-browse-link]')['href']).data, 'html.parser')
    assert last.select_one('#navigator-results-heading').get_text(strip=True) == '3 個項目'
    assert len(last.select('.gallery-card')) == 1
    landscape = BeautifulSoup(client.get(path.replace('shape=portrait', 'shape=landscape')).data, 'html.parser')
    assert [card['id'] for card in landscape.select('.gallery-card')] == [card['id'] for card in page.select('.gallery-card')]
    empty = BeautifulSoup(client.get(f'/navigator/?q=nomatches&media=album&ui={ui}').data, 'html.parser')
    assert empty.select_one('select[name="media"] option[value="album"][selected]')
    assert empty.select_one('.gallery-empty a')


def test_source_folders_share_shape_rules_and_legacy_type_links_still_choose_media_ratio(media_app):
    app, _ = media_app
    for kinds, scope in [(['image', 'image'], 'image'), (['video'], 'video'),
                         (['image', 'video'], ''), (['folder', 'image'], '')]:
        with app.test_request_context('/both/example/?shape=square'):
            html, status = render_source_browse(metadata={'name': 'Source examples'}, data=[
                {'id': str(index), 'name': kind, 'media_type': kind} for index, kind in enumerate(kinds)
            ])
            page = BeautifulSoup(html, 'html.parser')
            assert status == 200
            assert page.select_one('[data-gallery-shape="square"]')['data-media-scope'] == scope
    page = BeautifulSoup(app.test_client().get('/navigator/?type=image&source=local').data, 'html.parser')
    assert page.select_one('[data-media-scope="image"]')


def test_sort_form_uses_applied_filters_and_sorts_across_batches(media_app):
    app, _ = media_app
    client = app.test_client()
    first = client.get('/api/catalog/items?q=Reference&source=local&tags=design&media=video&limit=1').get_json()
    page = BeautifulSoup(client.get('/navigator/', query_string={
        'q': 'Reference', 'source': 'local', 'tags': 'design', 'media': 'video',
        'limit': 1, 'cursor': first['next_cursor'], 'view': 'list', 'shape': 'square', 'ui': 'curator',
    }).data, 'html.parser')
    form = page.select_one('#navigator-sort-form')
    fields = [(field['name'], field['value']) for field in form.select('input[type=hidden]')]
    assert not {'cursor', 'context', 'sort'} & {name for name, _ in fields}
    for pair in [('q', 'Reference'), ('source', 'local'), ('tags', 'design'), ('media', 'video'), ('view', 'list'), ('shape', 'square')]:
        assert pair in fields
    search_form = page.select_one('#navigator-query')
    assert search_form.select_one('#navigator-sort') is None
    assert not search_form.select('input[type=hidden]:is([name=q], [name=tags], [name=media], [name=cursor])')
    assert search_form.select_one('input[name=resume_scroll]')['value'] == '0'
    assert page.select_one('[data-catalog-sort] option[selected]')['value'] == 'relevance'
    from werkzeug.datastructures import MultiDict
    target = client.get('/navigator/', query_string=MultiDict([*fields, ('sort', 'title')]))
    titles = []
    while True:
        soup = BeautifulSoup(target.data, 'html.parser')
        titles.extend(card.get_text(strip=True) for card in soup.select('.gallery-card h3'))
        next_link = soup.select_one('[data-browse-link]')
        if not next_link:
            break
        target = client.get(next_link['href'])
    assert titles == ['Reference 0', 'Reference 1', 'Reference 2']


def test_removing_one_chip_keeps_other_filters_and_invalidates_paging(media_app):
    app, _ = media_app
    client = app.test_client()
    soup = BeautifulSoup(client.get('/navigator/?q=Reference&source=local&tags=design&tags=art&tag_mode=all&type=video&sort=title&limit=1&view=list&shape=square').data, 'html.parser')
    target = soup.select_one('a[aria-label="移除條件：art"]')['href']
    params = parse_qs(urlsplit(target).query)
    for key, value in [('q', 'Reference'), ('source', 'local'), ('tags', 'design'), ('tag_mode', 'all'), ('type', 'video'), ('sort', 'title'), ('limit', '1'), ('shape', 'square')]:
        assert params[key] == [value]
    assert not {'cursor', 'view'} & params.keys()
    assert BeautifulSoup(client.get(target).data, 'html.parser').select_one('.gallery-card')


def test_random_sort_redirect_retains_one_time_top_position_and_stable_seed(media_app):
    app, _ = media_app
    client = app.test_client()
    response = client.get('/navigator/?q=Reference&source=local&media=video&sort=random&limit=1&resume_scroll=0')
    params = parse_qs(urlsplit(response.location).query)
    assert int(params['seed'][0]) > 0
    assert params['resume_scroll'] == ['0']
    page = BeautifulSoup(client.get(response.location).data, 'html.parser')
    assert page.select_one('[data-resume-scroll]')['data-resume-scroll'] == '0'
    next_url = page.select_one('[data-browse-link]')['href']
    assert parse_qs(urlsplit(next_url).query)['seed'] == params['seed']
    assert 'resume_scroll' not in parse_qs(urlsplit(next_url).query)


@pytest.mark.parametrize('mode', ['general', 'nsfw'])
def test_mixed_collection_tabs_keep_search_sources_and_mode(media_app, mode):
    app, _ = media_app
    client = app.test_client()
    path = f'/navigator/?scope=all&q=Reference&source=local&source=eagle&mode={mode}&limit=1'
    for label, media in [('圖片', 'image'), ('影片', 'video'), ('圖集', 'album'), ('全部', '')]:
        page = BeautifulSoup(client.get(path).data, 'html.parser')
        assert page.select_one('.mixed-browse [data-gallery-view="masonry"][data-gallery-auto-columns]')
        links = page.select('.mixed-filter-bar .catalog-quick-nav a')
        assert [link.text for link in links] == ['全部', '圖片', '影片', '圖集']
        path = next(link['href'] for link in links if link.text == label)
        params = parse_qs(urlsplit(path).query)
        assert params.get('media', ['']) == [media]
        assert params['q'] == ['Reference']
        assert set(params['source']) == {'local', 'eagle'}
        assert params['mode'] == [mode]
        assert not {'cursor', 'channel'} & params.keys()
    for channel in ('video', 'album'):
        page = BeautifulSoup(client.get(f'/navigator/?channel={channel}').data, 'html.parser')
        assert page.select_one(f'.{channel}-browse .{channel}-filter-bar')
        assert not page.select_one('.mixed-filter-bar')


@pytest.mark.parametrize(('width', 'columns', 'ui'), [(1280, 5, 'workbench'), (1440, 6, 'baseline')])
def test_mixed_collection_desktop(media_app, width, columns, ui):
    from threading import Thread
    from playwright.sync_api import expect, sync_playwright
    from werkzeug.serving import make_server

    app, _ = media_app
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel='chrome', headless=True)
            page = browser.new_page(viewport={'width': width, 'height': 900})
            page.goto(f'http://127.0.0.1:{server.server_port}/navigator/?scope=all&ui={ui}')
            page.locator('.channel-source-filter > summary').click()
            page.locator('[data-source-shortcut][value=local]').click()
            search = page.locator('#navigator-q')
            search.fill('Reference')
            search.press('Enter')
            page.wait_for_url('**/*q=Reference*')
            bar = page.locator('.mixed-filter-bar')
            grid = page.locator('.mixed-browse .gallery-grid')
            for label, kind in [('圖片', 'image'), ('影片', 'video'), ('圖集', 'album'), ('全部', '')]:
                tab = bar.get_by_role('link', name=label, exact=True)
                tab.press('Enter')
                expect(tab).to_have_attribute('aria-current', 'page')
                expect(search).to_have_value('Reference')
                expect(page.locator('body')).to_have_attribute('data-browse-mode', 'general')
                expect(page.locator('[data-source-shortcut][aria-pressed=true]')).to_have_attribute('value', 'local')
                expect(grid).to_have_attribute('data-gallery-view', 'masonry')
                assert grid.evaluate('el => getComputedStyle(el).gridTemplateColumns.split(" ").length') == columns
                assert bar.evaluate('el => el.scrollWidth <= el.clientWidth && getComputedStyle(el).flexWrap === "nowrap"')
                kinds = grid.locator('.gallery-card').evaluate_all('cards => cards.map(c => c.dataset.mediaCategory)')
                assert set(kinds) == ({kind} if kind else {'image', 'video', 'album', 'page'})
                check_card_menu(page, grid.locator('.gallery-card').first)
            browser.close()
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
