"""Quick Explore counts match the Navigator destinations."""
import json
from dataclasses import replace
from pathlib import Path
from threading import Thread
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
from bs4 import BeautifulSoup
from sqlalchemy import event, text
from werkzeug.serving import make_server

from run import create_app
from src.file_handler.thumbnails.extensions import LOCAL_PROVIDER_ENV, load_local_provider
from src.flowinone.catalog.aliases import AliasService
from src.flowinone.catalog.browse import CatalogService
from src.flowinone.catalog.classification import ClassificationService
from src.flowinone.catalog.query import CatalogQuery
from src.flowinone.catalog.site_domains import site_domain_from_url
from src.flowinone.catalog.sync import CatalogSyncService
from src.flowinone.resource_library.database import get_resource_database
from test_eagle_albums import TITLE, albums


@pytest.fixture
def video_library(tmp_path, monkeypatch, automatic_local):
    monkeypatch.setattr('src.flowinone.web.common.compute_feature_flags', lambda: {})
    path = tmp_path / 'quick-explore.db'
    app = create_app({'TESTING': True, 'FLOWINONE_RESOURCE_DB_PATH': str(path),
                      'FLOWINONE_CATALOG_SYNC_INLINE': False, 'FLOWINONE_RESOURCE_LINK_THUMBNAILS': False})
    db = get_resource_database(path)
    sync = CatalogSyncService(db)
    entries = (
        ('Street A', 'street', 'A', '日本', 'local', 'https://example.test/a'),
        ('Street B', 'street', 'B', '台灣', 'local', 'https://stream.test/example.test'),
        ('Studio A', 'studio', 'Alias A', '台灣', 'local', 'http://www.EXAMPLE.test.:8443/a'),
        ('Studio B', 'studio', 'B', '台灣', 'local', 'https://m.example.test/b'),
        ('Outside source', 'street', 'B', '韓國', 'resources', 'https://example.test/b'),
        ('Different type', 'street', 'B', '韓國', 'local', 'https://example.test/photo'),
    )
    with db.write_transaction() as conn:
        for title, tag, person, country, source, original_url in entries:
            tags = [(tag, source), ('source-import', source)]
            if title == 'Studio B':
                tags.extend((f'collection label {index}', source) for index in range(9))
            item = sync._upsert(conn, identity_key=title, source_kind=source, source_key=title,
                item_type='image' if title == 'Different type' else 'video', title=title,
                detail_uri='/static/default_thumbnail.svg', original_url=original_url, tags=tags, duration_seconds=30,
                thumbnail_ref='/static/default_thumbnail.svg')
            for field, value in (('people', person), ('country', country)):
                conn.execute(text('INSERT INTO catalog_field_values VALUES(:id,:field,\'user\',json_array(:value),\'now\')'),
                             {'id': item, 'field': field, 'value': value})
    AliasService(db).save('people', 'Alias A', 'A')
    return app


def page(client, url):
    response = client.get(url)
    assert response.status_code == 200
    return BeautifulSoup(response.data, 'html.parser')


def option(soup, field, label):
    return soup.select_one(f'[data-explore-row="{field}"] [data-explore-choice="{label}"]')


def titles(soup):
    return {heading.get_text(strip=True) for heading in soup.select('[data-navigator-item] h3')}


def test_shared_choice_scope_partitions_sources_modes_and_catalog_revisions(video_library):
    database = get_resource_database(Path(video_library.config['FLOWINONE_RESOURCE_DB_PATH']))
    service = CatalogService(database)
    query = CatalogQuery.create(mode='general', sources=['local'])
    scans = []

    def capture(_conn, _cursor, statement, _params, _context, _many):
        if statement.startswith('WITH scope AS MATERIALIZED'):
            scans.append(statement)

    event.listen(database.engine, 'before_cursor_execute', capture)
    try:
        local = service.quick_explore_rows(query)
        assert dict(local['tags'])['street'] == 3
        assert dict(local['country']) == {'日本': 1, '台灣': 3, '韓國': 1}
        assert dict(local['people']) == {'A': 2, 'B': 3}
        assert len(scans) == 1
        assert service.quick_explore_rows(query) == local
        assert len(scans) == 1

        assert dict(service.quick_explore_rows(replace(query, sources=('resources',)))['tags']) == {'street': 1}
        assert not any(service.quick_explore_rows(replace(query, mode='music')).values())
        assert len(scans) == 3

        with database.engine.connect() as conn:
            item = conn.execute(text("SELECT id FROM catalog_items WHERE title='Street A'")).scalar_one()
        ClassificationService(database).replace_tags(item, ['refreshed tag'])
        refreshed = service.quick_explore_rows(query)
        assert dict(refreshed['tags'])['refreshed tag'] == 1
        assert len(scans) == 4
    finally:
        event.remove(database.engine, 'before_cursor_execute', capture)


@pytest.fixture
def album_website_library(albums, tmp_path, monkeypatch):
    app, client, db, sync, _catalog, _source, folders, items, *_ = albums
    provider = tmp_path / 'album_rules.py'
    provider.write_text('def media_url_rules():\n    return {"album": (("publisher.test", "/galleries/%"),)}\n')
    monkeypatch.setenv(LOCAL_PROVIDER_ENV, str(provider))
    load_local_provider.cache_clear()
    for item in items:
        if 'work' in item['folders']:
            item['original_url'] = f'https://www.publisher.test/assets/{item["id"]}'
            item['tags'] = ['outdoors']
        elif 'child' in item['folders']:
            item['original_url'] = 'https://reader.test/another-work/page'
            item['tags'] = ['outdoors']
        else:
            item['original_url'] = 'https://loose.test/image'
    for key, title, urls in (
        ('mixed', 'Mixed Websites', ['https://mixed.test/1', 'https://other.test/2']),
        ('incomplete', 'Missing Website', ['https://incomplete.test/1', '']),
    ):
        folders[key] = {'name': title, 'parent_id': 'parent', 'description': ''}
        for number, url in enumerate(urls, 1):
            items.append({'id': f'{key}-{number}', 'name': f'{number}.jpg', 'media_type': 'image',
                          'folders': [key], 'original_url': url})
    assert sync.sync(['eagle'])['eagle']['status'] == 'complete'
    with db.write_transaction() as conn:
        sync._upsert(conn, identity_key='web-album', source_kind='bookmarks', source_key='web-album',
            title='Website Album', item_type='web_page', original_url='https://publisher.test/galleries/website-album',
            detail_uri='https://publisher.test/galleries/website-album', tags=[('studio', 'bookmarks')])
    return app, client, sync, items


def test_quick_choices_replace_one_row_and_preserve_other_filters(video_library):
    client = video_library.test_client()
    soup = page(client, '/navigator/?media=video&source=local&sort=title&duration_min=10')
    assert soup.select_one('[data-quick-explore] h3').get_text(strip=True) == '快速探索'
    assert not option(soup, 'tags', 'source-import')
    assert not option(soup, 'people', 'Alias A')
    assert option(soup, 'people', 'A')['data-explore-count'] == '2'
    assert option(soup, 'country', '台灣')['data-explore-count'] == '3'
    assert not option(soup, 'country', '韓國')

    street = option(soup, 'tags', 'street')
    assert street['data-explore-count'] == '2'
    narrowed = page(client, street['href'])
    assert titles(narrowed) == {'Street A', 'Street B'}
    assert option(narrowed, 'tags', 'street')['aria-current'] == 'true'
    a = option(narrowed, 'people', 'A')
    assert a['data-explore-count'] == '1'
    picked = page(client, a['href'])
    assert titles(picked) == {'Street A'}
    assert not picked.select_one('[data-explore-row="country"]')

    studio = option(picked, 'tags', 'studio')
    assert studio['data-explore-count'] == '1'
    switched = page(client, studio['href'])
    assert titles(switched) == {'Studio A'}
    assert option(switched, 'people', 'A')['aria-current'] == 'true'
    assert 'aria-current' not in option(switched, 'tags', 'street')
    b = option(switched, 'people', 'B')
    assert titles(page(client, b['href'])) == {'Studio B'}
    assert titles(page(client, option(switched, 'people', 'A')['href'])) == {'Studio A', 'Studio B'}

    clear = switched.select_one('[data-explore-clear]')['href']
    params = parse_qs(urlsplit(clear).query)
    assert params['media'] == ['video'] and params['source'] == ['local']
    assert params['sort'] == ['title'] and params['duration_min'] == ['10.0']
    assert 'tags' not in params and 'attribute' not in params
    assert len(titles(page(client, clear))) == 4


def test_counts_apply_effective_classification_and_album_collapse(albums):
    _app, _client, db, _sync, service, *_rest = albums
    with db.engine.connect() as conn:
        work = conn.execute(text("SELECT album_id FROM catalog_album_members GROUP BY album_id ORDER BY COUNT(*) DESC LIMIT 1")).scalar_one()
        child, sibling = conn.execute(text("SELECT member_id FROM catalog_album_members WHERE album_id=:id ORDER BY member_id LIMIT 2"),
                                      {'id': work}).scalars().all()
    classification = ClassificationService(db)
    classification.update(work, {'people': ['Parent Person'], 'country': ['台灣']})
    classification.update(child, {'people': ['Child Person'], 'country': ['日本']})
    classification.replace_tags(work, ['same tag'])
    classification.replace_tags(child, ['same tag'])

    mixed = CatalogQuery.create(sources=['eagle'])
    assert dict(service.quick_explore_choices(mixed, 'tags'))['same tag'] == 1
    assert dict(service.quick_explore_choices(mixed, 'people'))['Parent Person'] == 1
    for base in (mixed, CatalogQuery.create(sources=['eagle'], media='image', presentation='works')):
        for field in ('tags', 'people', 'country'):
            for value, count in service.quick_explore_choices(base, field):
                changes = {'tags': (value,)} if field == 'tags' else {'attribute': (f'{field}={value}',)}
                actual = service.list(replace(base, **changes), include_facets=False, include_items=False)
                assert actual['total_estimate'] == count

    classification.update(sibling, {'people': ['Other Person'], 'country': ['台灣']})
    member_scope = CatalogQuery.create(channel='album', sources=['eagle'],
        attribute=['country=台灣'], attribute_scope='members')
    assert dict(service.quick_explore_choices(member_scope, 'people')) == {'Other Person': 1}
    matching_member = replace(member_scope, attribute=('country=日本',))
    assert dict(service.quick_explore_choices(matching_member, 'people'))['Child Person'] == 1


def test_video_website_choices_match_exact_domains_and_scope(video_library):
    client = video_library.test_client()
    initial = '/navigator/?media=video&source=local&sort=title&duration_min=10'
    listing = page(client, initial)
    website = option(listing, 'site_domain', 'example.test')
    assert website['data-explore-count'] == '2'
    assert option(listing, 'site_domain', 'm.example.test')['data-explore-count'] == '1'
    assert not option(listing, 'site_domain', 'static')
    assert not page(client, '/navigator/?channel=album&source=local').select_one('[data-explore-row="site_domain"]')

    picked = page(client, website['href'])
    assert titles(picked) == {'Street A', 'Studio A'}
    assert picked.select_one('#navigator-query input[name="site_domain"]')['value'] == 'example.test'
    street = option(picked, 'tags', 'street')
    assert street['data-explore-count'] == '1'
    combined = page(client, street['href'])
    assert titles(combined) == {'Street A'}
    stream = option(combined, 'site_domain', 'stream.test')
    assert stream['data-explore-count'] == '1'
    switched = page(client, stream['href'])
    assert titles(switched) == {'Street B'}
    assert option(switched, 'site_domain', 'stream.test')['aria-current'] == 'true'
    assert option(switched, 'tags', 'street')['aria-current'] == 'true'
    assert titles(page(client, option(switched, 'site_domain', 'stream.test')['href'])) == {'Street A', 'Street B'}

    clear = switched.select_one('[data-explore-clear]')['href']
    params = parse_qs(urlsplit(clear).query)
    assert params['source'] == ['local'] and params['media'] == ['video']
    assert params['sort'] == ['title'] and params['duration_min'] == ['10.0']
    assert 'site_domain' not in params and 'tags' not in params
    assert len(titles(page(client, clear))) == 4

    video_channel = '/navigator/?channel=video&source=local&sort=title&duration_min=10'
    paged = page(client, video_channel + '&site_domain=WWW.EXAMPLE.TEST.&limit=1')
    assert titles(paged) == {'Street A'}
    next_url = paged.select_one('[data-browse-next]')['href']
    assert parse_qs(urlsplit(next_url).query)['site_domain'] == ['example.test']
    assert titles(page(client, next_url)) == {'Studio A'}
    payload = client.get('/api/catalog/items?channel=video&source=local&site_domain=example.test').json
    assert payload['total_estimate'] == 2 and payload['query']['site_domain'] == 'example.test'
    assert client.get('/navigator/?channel=video&site_domain=example.test%2Fpath').status_code == 400

    query = CatalogQuery.create(channel='video', sources=['local'], site_domain='example.test')
    saved = client.post('/api/catalog/saved-searches', json={'label': 'Original website', 'query': query.public_dict()})
    assert saved.status_code == 201
    reopened = client.get(f'/navigator/views/{saved.json["id"]}/', follow_redirects=True)
    assert titles(BeautifulSoup(reopened.data, 'html.parser')) == {'Street A', 'Studio A'}

    video_site = page(client, video_channel + '&site_domain=example.test')
    editor = page(client, video_site.select_one('a[href*="capture=1"]')['href'])
    form = {'csrf_token': editor.select_one('input[name="csrf_token"]')['value'], 'action': 'preview',
            'label': 'Original website', 'collection_mode': 'general', 'sources': ['local'], 'media': 'video',
            'site_domain': editor.select_one('input[name="site_domain"]')['value']}
    preview = client.post('/library/collections/new/', data=form)
    assert '2 個符合項目' in BeautifulSoup(preview.data, 'html.parser').select_one('[data-collection-preview]').text
    unfiltered = client.post('/library/collections/new/', data={**form, 'clear_site_domain': '1'})
    assert '4 個符合項目' in BeautifulSoup(unfiltered.data, 'html.parser').select_one('[data-collection-preview]').text


def test_collection_website_choices_cover_multiple_media_types(video_library):
    client = video_library.test_client()
    listing = page(client, '/navigator/?scope=all&source=local&tags=street&sort=title')
    website = option(listing, 'site_domain', 'example.test')
    assert website['data-explore-count'] == '2'
    params = parse_qs(urlsplit(website['href']).query)
    assert params['source'] == ['local'] and params['tags'] == ['street'] and params['sort'] == ['title']
    assert 'channel' not in params and 'media' not in params
    selected = page(client, website['href'])
    assert titles(selected) == {'Street A', 'Different type'}
    active = option(selected, 'site_domain', 'example.test')
    assert active['aria-current'] == 'true'
    assert titles(page(client, active['href'])) == {'Street A', 'Street B', 'Different type'}


def test_original_website_uses_work_url_across_eagle_and_local_origins(albums):
    _app, client, db, sync, *_rest = albums
    with db.write_transaction() as conn:
        for title, source, original_url in (
            ('Eagle and Local', 'eagle', 'https://www.publisher.test/a'),
            ('Eagle and Local', 'local', 'https://secondary.test/a'),
            ('Eagle Only', 'eagle', 'https://publisher.test/b'),
            ('Local Without URL', 'local', ''),
            ('Lookalike Website', 'local', 'https://publisher.test.lookalike.test/a'),
        ):
            sync._upsert(conn, identity_key=title, source_kind=source, source_key=title,
                item_type='video', title=title, original_url=original_url,
                detail_uri='https://launch-target.test/redirect')
    path = '/navigator/?media=video'
    listing = page(client, path + '&source=local&source=eagle')
    publisher = option(listing, 'site_domain', 'publisher.test')
    assert publisher['data-explore-count'] == '2'
    assert not option(listing, 'site_domain', 'launch-target.test')
    assert not option(listing, 'site_domain', 'secondary.test')
    assert titles(page(client, publisher['href'])) == {'Eagle and Local', 'Eagle Only'}
    local = page(client, path + '&source=local&site_domain=publisher.test')
    assert titles(local) == {'Eagle and Local'}
    assert option(local, 'site_domain', 'publisher.test')['data-explore-count'] == '1'


def test_album_website_filters_count_books_and_keep_the_reader_return(album_website_library):
    _app, client, sync, items = album_website_library
    path = '/navigator/?channel=album&source=eagle&source=bookmarks&sort=title'
    initial = page(client, path)
    assert initial.select_one('#navigator-results-heading').text == '5 本圖集'
    assert {'Mixed Websites', 'Missing Website'} <= titles(initial)
    assert {link['data-explore-choice']: link['data-explore-count'] for link in
            initial.select('[data-explore-row="site_domain"] [data-explore-choice]')} == {
                'publisher.test': '2', 'reader.test': '1',
            }

    selected = page(client, option(initial, 'site_domain', 'publisher.test')['href'])
    assert titles(selected) == {TITLE, 'Website Album'}
    assert selected.select_one('#navigator-results-heading').text == '2 本圖集'
    outdoors = option(selected, 'tags', 'outdoors')
    assert outdoors['data-explore-count'] == '1'
    narrowed = page(client, outdoors['href'])
    assert titles(narrowed) == {TITLE}
    assert narrowed.select_one('#navigator-results-heading').text == '1 本圖集'
    reader_site = option(narrowed, 'site_domain', 'reader.test')
    assert reader_site['data-explore-count'] == '1'
    switched = page(client, reader_site['href'])
    assert titles(switched) == {'另一章'}
    assert option(switched, 'site_domain', 'reader.test')['aria-current'] == 'true'
    assert option(switched, 'tags', 'outdoors')['aria-current'] == 'true'
    removed = page(client, option(switched, 'site_domain', 'reader.test')['href'])
    assert titles(removed) == {TITLE, '另一章'}

    cover = narrowed.select_one('.gallery-card')
    reader_link = cover.select_one('.gallery-card-media')['href']
    assert 'site_domain' not in parse_qs(urlsplit(reader_link).query)
    reader = page(client, reader_link)
    assert not reader.select_one('[data-explore-row="site_domain"]')
    assert reader.select_one('#navigator-results-heading').text == '101 個項目'
    back = reader.select_one('[data-album-return]')['href']
    destination = urlsplit(back)
    assert destination.fragment == cover['id']
    params = parse_qs(destination.query)
    assert params['site_domain'] == ['publisher.test'] and params['tags'] == ['outdoors']
    assert titles(page(client, back)) == {TITLE}

    paged = page(client, path + '&site_domain=publisher.test&limit=1')
    next_link = paged.select_one('[data-browse-next]')['href']
    assert parse_qs(urlsplit(next_link).query)['site_domain'] == ['publisher.test']
    assert titles(paged) | titles(page(client, next_link)) == {TITLE, 'Website Album'}

    bookmark_scope = page(client, '/navigator/?channel=album&source=bookmarks&site_domain=publisher.test')
    assert titles(bookmark_scope) == {'Website Album'}
    assert option(bookmark_scope, 'site_domain', 'publisher.test')['data-explore-count'] == '1'

    # A member's source change invalidates both the site choices and the results.
    next(item for item in items if item['id'] == 'page-1')['original_url'] = 'https://other.test/page'
    assert sync.sync(['eagle'])['eagle']['status'] == 'complete'
    refreshed = page(client, path)
    publisher = option(refreshed, 'site_domain', 'publisher.test')
    assert publisher['data-explore-count'] == '1'
    assert titles(page(client, publisher['href'])) == {'Website Album'}


@pytest.mark.parametrize(('value', 'expected'), [
    ('https://WWW.Example.test.:443/video', 'example.test'),
    ('http://m.example.test/video?url=example.test', 'm.example.test'),
    ('https://例子.test/a', 'xn--fsqu00a.test'),
    ('https://example.test@another.test/clip', 'another.test'),
    ('https://example.test:bad/clip', ''),
    ('file://example.test/a.mp4', ''),
    ('/video/example.test/a.mp4', ''),
    (None, ''),
])
def test_site_domain_uses_only_the_http_hostname(value, expected):
    assert site_domain_from_url(value) == expected


def open_album_filters(tab):
    tab.locator('.catalog-result-options > summary').click()
    tab.locator('.navigator-advanced > summary').click()


@pytest.mark.parametrize(('width', 'ui'), [(1280, 'workbench'), (1440, 'baseline')])
def test_album_website_desktop(album_website_library, width, ui):
    from playwright.sync_api import expect, sync_playwright

    app, _client, *_ = album_website_library
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel='chrome', headless=True)
            tab = browser.new_page(viewport={'width': width, 'height': 900})
            tab.goto(f'http://127.0.0.1:{server.server_port}/navigator/?channel=album&source=eagle&ui={ui}')
            gallery = tab.locator('.album-browse .gallery-grid')
            columns = '5' if width == 1280 else '6'
            expect(gallery).to_have_attribute('data-gallery-view', 'masonry')
            expect(gallery).to_have_attribute('data-gallery-columns', columns)
            expect(gallery.locator('.gallery-card-media').first).to_have_css('aspect-ratio', 'auto')
            expect(gallery.locator('.navigator-favorite').first).to_have_css('opacity', '0')
            tab.locator('.catalog-result-options > summary').click()
            tab.get_by_role('button', name='網格', exact=True).press('Enter')
            assert parse_qs(urlsplit(tab.url).query)['view'] == ['grid']
            tab.reload()
            expect(gallery).to_have_attribute('data-gallery-view', 'grid')
            tab.locator('.catalog-result-options > summary').click()
            tab.get_by_role('button', name='瀑布流', exact=True).press('Enter')
            assert 'view' not in parse_qs(urlsplit(tab.url).query)
            tab.keyboard.press('Escape')
            open_album_filters(tab)
            panel = tab.get_by_role('navigation', name='快速探索')
            website = panel.locator('[data-explore-choice="publisher.test"]')
            expect(website).to_be_visible()
            with tab.expect_navigation(wait_until='load'):
                website.press('Enter')
            expect(website).to_have_attribute('aria-current', 'true')
            expect(website).to_be_focused()
            panel.locator('[data-explore-choice="outdoors"]').click()
            expect(tab.locator('#navigator-results-heading')).to_have_text('1 本圖集')
            expect(panel.locator('[data-explore-choice="outdoors"]')).to_have_attribute('aria-current', 'true')
            panel.locator('[data-explore-choice="reader.test"]').click()
            expect(tab.locator('[data-navigator-item] h3')).to_have_text('另一章')
            panel.locator('[data-explore-choice="publisher.test"]').click()
            expect(tab.locator('[data-navigator-item] h3')).to_have_text(TITLE)
            tab.locator('[data-navigator-item] .gallery-card-media').click()
            expect(tab.locator('#navigator-results-heading')).to_have_text('101 個項目')
            tab.locator('[data-album-return]').click()
            open_album_filters(tab)
            expect(website).to_have_attribute('aria-current', 'true')
            assert urlsplit(tab.url).fragment.startswith('item-')
            assert tab.evaluate('document.documentElement.scrollWidth <= innerWidth')
    finally:
        server.shutdown()
        thread.join()


@pytest.mark.parametrize(('width', 'ui'), [(1280, 'workbench'), (1440, 'baseline')])
def test_quick_explore_desktop(video_library, width, ui):
    from playwright.sync_api import expect, sync_playwright

    server = make_server('127.0.0.1', 0, video_library, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel='chrome', headless=True)
            tab = browser.new_page(viewport={'width': width, 'height': 900})
            errors = []
            tab.on('pageerror', lambda error: errors.append(str(error)))
            video_url = f'http://127.0.0.1:{server.server_port}/navigator/?media=video&source=local&ui={ui}'
            tab.goto(video_url)
            open_album_filters(tab)
            panel = tab.get_by_role('navigation', name='快速探索')
            street = panel.locator('[data-explore-choice="street"]')
            expect(panel.get_by_role('heading', name='快速探索')).to_be_visible()
            expect(street).to_be_in_viewport()
            expect(panel.locator('[data-explore-choice="example.test"]')).to_be_in_viewport()
            street.press('Enter')
            expect(street).to_have_attribute('aria-current', 'true')
            expect(street).to_be_focused()
            panel.locator('[data-explore-choice="A"]').click()
            expect(tab.locator('[data-navigator-item] h3')).to_have_text('Street A')
            panel.get_by_role('link', name='清除快選').click()
            expect(tab.locator('[data-navigator-item]')).to_have_count(4)
            panel.get_by_label('更多標籤').click()
            search = panel.get_by_role('searchbox', name='搜尋標籤')
            expect(search).to_be_focused()
            search.fill('collection label 8')
            panel.get_by_role('link', name='collection label 8 1').press('Enter')
            expect(tab.locator('[data-navigator-item] h3')).to_have_text('Studio B')

            tab.goto(video_url)
            open_album_filters(tab)
            website = panel.locator('[data-explore-choice="example.test"]')
            website.focus()
            expect(website).to_be_focused()
            with tab.expect_navigation(wait_until='load'):
                tab.keyboard.press('Enter')
            expect(website).to_have_attribute('aria-current', 'true')
            expect(website).to_be_focused()
            panel.locator('[data-explore-choice="street"]').click()
            expect(tab.locator('[data-navigator-item] h3')).to_have_text('Street A')
            panel.locator('[data-explore-choice="stream.test"]').click()
            expect(tab.locator('[data-navigator-item] h3')).to_have_text('Street B')

            db = get_resource_database(Path(video_library.config['FLOWINONE_RESOURCE_DB_PATH']))
            sync = CatalogSyncService(db)
            with db.write_transaction() as conn:
                for index in range(7):
                    title = f'Additional video {index}'
                    sync._upsert(conn, identity_key=title, source_kind='local', source_key=title,
                        title=title, item_type='video', original_url=f'https://site{index}.test/video',
                        detail_uri='/static/default_thumbnail.svg', thumbnail_ref='/static/default_thumbnail.svg')
            tab.goto(video_url + '&q=Additional')
            open_album_filters(tab)
            panel.get_by_label('更多原始網站').click()
            site_search = panel.get_by_role('searchbox', name='搜尋原始網站')
            expect(site_search).to_be_focused()
            site_search.fill('site6.test')
            panel.get_by_role('link', name='site6.test 1').press('Enter')
            expect(tab.locator('[data-navigator-item] h3')).to_have_text('Additional video 6')
            assert parse_qs(urlsplit(tab.url).query)['site_domain'] == ['site6.test']
            assert tab.evaluate('document.documentElement.scrollWidth <= innerWidth')

            tab.goto(f'http://127.0.0.1:{server.server_port}/navigator/?scope=all&source=local&tags=street&ui={ui}')
            open_album_filters(tab)
            expect(website).to_be_in_viewport()
            website.click()
            expect(website).to_have_attribute('aria-current', 'true')
            expect(tab.locator('[data-navigator-item][data-name="different type"]')).to_be_visible()
            assert not errors
    finally:
        server.shutdown()
        thread.join()


@pytest.fixture
def album_detail_library(album_website_library):
    app, client, sync, _items = album_website_library
    db = sync.database
    with db.write_transaction() as conn:
        book, member = conn.execute(text("""
            SELECT i.id, m.member_id FROM catalog_items i
            JOIN catalog_album_members m ON m.album_id=i.id
            JOIN catalog_items child ON child.id=m.member_id AND child.title='1.jpg'
            WHERE i.title=:title
        """), {'title': TITLE}).one()
        related = []
        for number in range(6):
            title = f'Photo essay {number}'
            url = f'https://publisher.test/galleries/photo-essay-{number}'
            related.append(sync._upsert(conn, identity_key=title, source_kind='bookmarks', source_key=title,
                item_type='web_page', title=title, original_url=url, detail_uri=url, tags=[('outdoors', 'bookmarks')]))
    classification = ClassificationService(db)
    classification.update(book, {'people': ['Shared person'], 'topics': ['Photography']}, tags=['Fixture Press'])
    classification.update(member, {'people': ['One page only']})
    classification.update(related[0], {'people': ['Shared person']})
    return app, client, book, member, related


def test_album_detail_metadata_recommendations_and_resume_keep_scope(album_detail_library):
    _app, client, book, member, related = album_detail_library
    search = '/navigator/?channel=album&source=eagle&source=bookmarks&tags=outdoors&sort=title'
    results = page(client, search)
    cover = results.select_one(f'#item-{book} .gallery-card-media')
    assert urlsplit(cover['href']).path == f'/albums/{book}/'
    assert not results.select_one('[data-album-detail]')
    detail = page(client, cover['href'])
    assert detail.select_one('[data-album-detail] h1').text == TITLE
    assert detail.select_one('[data-album-reader]')
    metadata = {link.get_text(' ', strip=True): link for link in detail.select('.album-metadata a')}
    assert '發布商' not in [entry.text for entry in detail.select('.album-metadata dt')]
    for label, key, value in (
        ('Shared person', 'attribute', 'people=Shared person'),
        ('outdoors', 'tags', 'outdoors'),
        ('Photography', 'attribute', 'topics=Photography'),
        ('publisher.test', 'site_domain', 'publisher.test'),
    ):
        params = parse_qs(urlsplit(metadata[label]['href']).query)
        assert params[key] == [value]
        assert params['channel'] == ['album'] and params['source'] == ['eagle', 'bookmarks']
        assert book in {card['data-navigator-item'] for card in page(client, metadata[label]['href']).select('.gallery-card')}
    partial = metadata['One page only 部分頁面']['href']
    assert parse_qs(urlsplit(partial).query)['attribute_scope'] == ['members']
    assert titles(page(client, partial)) == {TITLE}
    recommendations = detail.select('[data-related-album]')
    assert recommendations[0]['data-related-album'] == related[0]
    assert recommendations[0].small.text == '同人物'
    assert detail.select_one('.album-more-related [data-related-album]')
    assert book not in {link['data-related-album'] for link in recommendations}
    website = page(client, recommendations[0]['href'])
    assert website.select_one('[data-album-detail] h1').text == 'Photo essay 0'
    original = website.select_one('.album-heading .media-origin')
    assert original.get_text(strip=True) == '開啟原站'
    assert original['href'] == 'https://publisher.test/galleries/photo-essay-0'
    assert results.select_one(f'#item-{related[0]} .album-source-link')['href'] == original['href']
    assert website.select_one('[data-album-return]')['href'] == detail.select_one('[data-album-return]')['href']
    assert client.get(f'/albums/{related[0]}/?source=eagle').status_code == 404
    web_result = page(client, '/navigator/?channel=album&source=bookmarks&q=Website+Album')
    web_card = web_result.select_one('[data-navigator-item]')
    web_detail = page(client, web_card.select_one('.gallery-card-media')['href'])
    related_section = web_detail.select_one('.album-related')
    assert not related_section.select('[data-related-album]')
    assert '目前範圍內沒有相似圖集。' in related_section.get_text(strip=True)

    site_filter = web_detail.select_one('.album-metadata').find('a', string='publisher.test')
    assert parse_qs(urlsplit(site_filter['href']).query)['site_domain'] == ['publisher.test']
    same_site = page(client, site_filter['href'])
    assert {card['data-navigator-item'] for card in same_site.select('[data-navigator-item]')} == {
        web_card['data-navigator-item'], *related,
    }

    config = json.loads(detail.select_one('[data-album-reader]')['data-album-reader'])
    assert client.post(f'/api/catalog/items/{book}/progress', json={
        'member_id': member, 'query': config['query'], 'context': config['context'],
    }).status_code == 200
    detail = page(client, cover['href'])
    resume = detail.select_one('a[data-album-resume]:not([hidden])')
    assert resume.get_text(strip=True) == '繼續看'
    resumed = client.get(resume['href'])
    assert resumed.status_code == 302
    assert urlsplit(resumed.location).path == f'/albums/{book}/'
    assert urlsplit(resumed.location).fragment == f'item-{member}'
    assert parse_qs(urlsplit(resumed.location).query)['open_viewer'] == ['1']
    back = page(client, resumed.location).select_one('[data-album-return]')['href']
    destination = urlsplit(back)
    assert destination.path == '/navigator/'
    assert parse_qs(destination.query) == {
        **parse_qs(urlsplit(search).query),
        'mode': ['general'],
    }
    assert destination.fragment == f'item-{book}'
    assert page(client, back).select_one('body')['data-browse-mode'] == 'general'


def test_album_edit_updates_existing_filter_counts_atomically(album_detail_library):
    _app, client, book, member, _related = album_detail_library
    filters = '/navigator/?channel=album&source=eagle&'
    fields = {'people': 'New person', 'topics': 'New topic'}
    destinations = {value: filters + urlencode({'attribute': f'{key}={value}'}) for key, value in fields.items()}
    destinations['whole-book-tag'] = filters + 'tags=whole-book-tag'
    searches = [filters + urlencode({'q': value}) for value in (*destinations, '★')]
    for destination in destinations.values():
        assert page(client, destination).select_one('#navigator-results-heading').text == '0 本圖集'
    for search in searches:
        assert page(client, search).select_one('#navigator-results-heading').text == '0 本圖集'

    original = filters + 'q=' + TITLE
    cover = page(client, original).select_one(f'#item-{book} .gallery-card-media')
    detail = page(client, cover['href'])
    form = detail.select_one('[data-classification-editor]')
    assert not form.select_one('[name=value_publisher]')
    data = {'csrf_token': form.select_one('[name=csrf_token]')['value'], 'personal_tags': 'whole-book-tag\n★'}
    for key, value in fields.items():
        data.update({f'mode_{key}': 'user', f'value_{key}': value})
    bad = client.post(form['action'], data={**data, 'personal_tags': 'x' * 500})
    assert bad.status_code == 400
    error = BeautifulSoup(bad.data, 'html.parser')
    assert error.select_one('.classification-editor[open] [name=value_people]').text == 'New person'
    assert titles(page(client, destinations['New person'])) == set()

    saved = client.post(form['action'], data={**data, 'mode_country': 'user', 'value_country': 'TW'})
    assert saved.status_code == 303
    assert urlsplit(saved.location).path == f'/albums/{book}/'
    detail = page(client, saved.location)
    assert detail.find(string='作品資料已儲存。')
    assert detail.select_one('[data-album-return]')['href'].endswith(f'#item-{book}')
    assert detail.select_one('[data-album-reader]')
    assert '作品地區' not in [entry.text for entry in detail.select('.album-metadata dt')]
    for link in detail.select('.album-metadata a'):
        value = link.get_text(strip=True)
        if value in destinations:
            result = page(client, link['href'])
            assert titles(result) == {TITLE}
            assert result.select_one('#navigator-results-heading').text == '1 本圖集'
    assert set(destinations) <= {link.get_text(strip=True) for link in detail.select('.album-metadata a')}
    for search in searches:
        result = page(client, search)
        assert result.select_one('#navigator-results-heading').text == '1 本圖集', search
        assert [card['data-navigator-item'] for card in result.select('[data-navigator-item]')] == [book]
    item = client.get(f'/api/catalog/items/{member}?source=eagle').json
    assert item['classification']['own']['people']['values'] == ['One page only']


def test_album_text_search_counts_books_once_across_pages(albums):
    _app, client, db, _sync, catalog, *_ = albums
    book = catalog.list(CatalogQuery.create(channel='album', q=TITLE))['items'][0]['id']
    with db.engine.connect() as conn:
        members = conn.execute(text('SELECT member_id FROM catalog_album_members WHERE album_id=:id'),
                               {'id': book}).scalars().all()
    classification = ClassificationService(db)
    for member in members:
        classification.update(member, {'topics': ['共同題材']})
    classification.update(members[0], {'people': ['Page Only']})
    with db.write_transaction() as conn:
        second = CatalogSyncService(db)._upsert(
            conn, identity_key='second-book', source_kind='local', source_key='second-book',
            title='共同題材', item_type='album', detail_uri='/static/default_thumbnail.svg',
        )
    classification.update(second, {'topics': ['共同題材']})
    search = '/navigator/?channel=album&limit=1&'
    result = page(client, search + urlencode({'q': '共同題材'}))
    found = []
    while True:
        assert result.select_one('#navigator-results-heading').text == '2 本圖集'
        cards = result.select('[data-navigator-item]')
        assert len(cards) == 1
        found.append(cards[0]['data-navigator-item'])
        link = result.select_one('[data-browse-next]')
        if not link:
            break
        assert len(found) < 2
        result = page(client, link['href'])
    assert found == [second, book]
    assert page(client, search + urlencode({'q': 'Page Only'})).select_one('#navigator-results-heading').text == '0 本圖集'


@pytest.mark.parametrize(('width', 'ui'), [(1280, 'workbench'), (1440, 'baseline')])
def test_album_detail_desktop_from_appended_cover(album_detail_library, monkeypatch, width, ui):
    from types import SimpleNamespace
    from playwright.sync_api import expect, sync_playwright

    app, _client, book, member, related = album_detail_library
    monkeypatch.setattr('src.flowinone.catalog.api.get_eagle_image_details', lambda _: (
        {}, SimpleNamespace(source_url='/static/default_thumbnail.svg')))
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel='chrome', headless=True)
            tab = browser.new_page(viewport={'width': width, 'height': 900})
            errors = []
            tab.on('pageerror', lambda error: errors.append(str(error)))
            root = f'http://127.0.0.1:{server.server_port}'
            browse_url = root + f'/navigator/?channel=album&source=eagle&source=bookmarks&ui={ui}'
            tab.goto(browse_url)
            explore = tab.get_by_role('navigation', name='快速探索')
            person = explore.locator('[data-explore-row=people] [data-explore-choice="Browser person"]')
            tag = explore.locator('[data-explore-row=tags] [data-explore-choice="Browser publisher"]')
            topic = tab.locator('#navigator-field-topics')
            expect(person).to_have_count(0)
            expect(tag).to_have_count(0)
            expect(topic.locator('option[value="topics=Browser topic"]')).to_have_count(0)
            url = root + f'/navigator/?channel=album&source=eagle&source=bookmarks&site_domain=publisher.test&q={TITLE}&limit=1&ui={ui}'
            tab.goto(url)
            tab.locator('.catalog-result-options > summary').click()
            tab.locator('[data-gallery-columns-option="1"]').click()
            tab.locator('#navigator-q').press('Enter')
            expect(tab.locator('[data-gallery-view]')).to_have_attribute('data-gallery-view', 'masonry')
            tab.locator('.catalog-result-options > summary').click()
            tab.locator('[data-gallery-columns-option="2"]').click()
            expect(tab.locator('[data-gallery-view]')).to_have_attribute('data-gallery-columns', '2')
            tab.locator(f'#item-{book} .gallery-card-media').press('Enter')
            expect(tab.locator('[data-album-detail] h1')).to_have_text(TITLE)
            grid = tab.locator('[data-gallery-view]')
            assert grid.evaluate("(grid) => getComputedStyle(grid).gridTemplateColumns.split(' ').length") == 4
            expect(tab.locator('.navigator-advanced')).to_have_count(0)
            expect(tab.locator('.album-info')).not_to_have_attribute('open', '')
            tab.locator('.album-info > summary').click()
            expect(tab.locator('.album-info')).to_have_attribute('open', '')
            for label, condition, result_title in (
                ('Shared person', {'attribute': ['people=Shared person'], 'attribute_scope': ['effective']}, 'Photo essay 0'),
                ('One page only 部分頁面', {'attribute': ['people=One page only'], 'attribute_scope': ['members']}, TITLE),
                ('Photography', {'attribute': ['topics=Photography'], 'attribute_scope': ['effective']}, TITLE),
                ('Fixture Press', {'tags': ['Fixture Press'], 'tag_mode': ['any']}, TITLE),
                ('publisher.test', {'site_domain': ['publisher.test']}, 'Website Album'),
                ('outdoors', {'tags': ['outdoors'], 'tag_mode': ['any']}, '另一章'),
            ):
                link = tab.locator('.album-metadata').get_by_role('link', name=label, exact=True)
                link.evaluate('(link) => window.scrollBy(0, link.getBoundingClientRect().top - 130)')
                original_top = link.bounding_box()['y']
                link.press('Enter')
                destination = urlsplit(tab.url)
                assert destination.path == '/navigator/'
                params = parse_qs(destination.query)
                assert params['channel'] == ['album'] and params['source'] == ['eagle', 'bookmarks']
                scope_keys = {'channel', 'media', 'mode', 'scope', 'source', 'sort', 'limit', 'ui'}
                assert {key: value for key, value in params.items() if key not in scope_keys} == condition
                expect(tab.locator('[data-navigator-item] h3').filter(has_text=result_title)).to_have_count(1)
                tab.go_back()
                expect(link).to_be_focused()
                assert abs(link.bounding_box()['y'] - original_top) <= 2
            tab.locator('[data-gallery-columns-option="2"]').click()
            assert grid.evaluate("(grid) => getComputedStyle(grid).gridTemplateColumns.split(' ').length") == 2
            assert tab.locator('.media-gallery').bounding_box()['y'] < tab.locator('.album-related').bounding_box()['y']
            tab.get_by_role('link', name='接著看 ↓').click()
            more = tab.get_by_text('更多推薦', exact=True)
            more.press('Enter')
            expect(tab.locator('.album-more-related')).to_have_attribute('open', '')
            tab.locator(f'[data-related-album="{related[0]}"]').click()
            expect(tab.locator('[data-album-detail] h1')).to_have_text('Photo essay 0')
            assert tab.evaluate('document.documentElement.scrollWidth <= innerWidth')
            website_person = tab.locator('.album-metadata').get_by_role('link', name='Shared person', exact=True)
            expect(website_person).to_be_visible()
            website_top = website_person.bounding_box()['y']
            website_person.click()
            expect(tab.locator('[data-navigator-item] h3').filter(has_text='Photo essay 0')).to_have_count(1)
            tab.go_back()
            expect(website_person).to_be_focused()
            assert abs(website_person.bounding_box()['y'] - website_top) <= 2
            tab.locator('[data-album-return]').click()
            expect(tab.locator(f'#item-{book}')).to_be_in_viewport()
            assert urlsplit(tab.url).fragment == f'item-{book}'
            assert parse_qs(urlsplit(tab.url).query)['site_domain'] == ['publisher.test']

            tab.goto(root + f'/navigator/?channel=album&source=eagle&tags=outdoors&sort=title&limit=1&ui={ui}')
            expect(tab.locator(f'#item-{book}')).to_have_count(0)
            tab.locator('[data-browse-next]').click()
            tab.locator(f'#item-{book} .gallery-card-media').click()
            expect(tab.locator('[data-album-detail] h1')).to_have_text(TITLE)
            assert tab.evaluate('document.documentElement.scrollWidth <= innerWidth')
            tab.locator('[data-gallery-columns-option="5"]').click()
            expect(tab.locator('[data-gallery-view]')).to_have_attribute('data-gallery-columns', '5')
            tab.locator('[data-gallery-columns-option="1"]').click()
            expect(tab.locator('[data-gallery-view]')).to_have_attribute('data-gallery-view', 'list')
            expect(tab.locator(f'#item-{member} [data-continuous-media]')).to_be_visible()
            expect(tab.locator(f'#item-{member} .gallery-card-media')).to_be_hidden()
            tab.locator('.classification-editor summary').press('Enter')
            tab.locator('[name=mode_people]').select_option('user')
            tab.locator('[name=value_people]').fill('Shared person\nBrowser person')
            tab.locator('[name=mode_topics]').select_option('user')
            tab.locator('[name=value_topics]').fill('Browser topic')
            tab.locator('[name=personal_tags]').fill('Browser publisher')
            tab.get_by_role('button', name='儲存作品資料').click()
            expect(tab.get_by_role('status').filter(has_text='作品資料已儲存。')).to_be_visible()
            tab.locator('.album-info > summary').click()
            expect(tab.locator('.album-metadata').get_by_role('link', name='Browser publisher')).to_be_visible()
            tab.locator(f'#item-{member}').evaluate("(card) => card.scrollIntoView({block: 'center'})")
            expect(tab.locator('[data-reading-status]')).to_have_text('已保存第 1／100 頁')
            tab.reload()
            tab.get_by_role('link', name='繼續看').click()
            expect(tab.get_by_role('dialog', name='圖片檢視器')).to_be_visible()
            tab.keyboard.press('Escape')
            expect(tab.locator(f'#item-{member}')).to_be_in_viewport()
            tab.locator('[data-album-return]').click()
            expect(tab.locator(f'#item-{book}')).to_be_in_viewport()
            expect(tab.locator('[data-gallery-view]')).to_have_attribute('data-gallery-view', 'masonry')
            expect(tab.locator('[data-gallery-view]')).to_have_attribute('data-gallery-columns', '2')
            assert urlsplit(tab.url).fragment == f'item-{book}'
            assert 'cursor' not in parse_qs(urlsplit(tab.url).query)

            results = tab.locator('[data-navigator-item]')
            count = tab.locator('#navigator-results-heading')
            tab.goto(browse_url)
            open_album_filters(tab)
            expect(person).to_have_attribute('data-explore-count', '1')
            person.press('Enter')
            expect(person).to_have_attribute('aria-current', 'true')
            expect(count).to_have_text('1 本圖集')
            expect(results).to_have_count(1)
            expect(results).to_have_attribute('data-navigator-item', book)

            tab.goto(browse_url)
            open_album_filters(tab)
            expect(tag).to_have_attribute('data-explore-count', '1')
            tag.click()
            expect(tag).to_have_attribute('aria-current', 'true')
            expect(count).to_have_text('1 本圖集')
            expect(results).to_have_count(1)
            expect(results).to_have_attribute('data-navigator-item', book)

            tab.goto(browse_url)
            open_album_filters(tab)
            shared = explore.locator('[data-explore-row=people] [data-explore-choice="Shared person"]')
            expect(shared).to_have_attribute('data-explore-count', '2')
            shared.click()
            expect(count).to_have_text('2 本圖集')
            expect(results).to_have_count(2)
            expect(tag).to_have_attribute('data-explore-count', '1')
            tag.click()
            expect(shared).to_have_attribute('aria-current', 'true')
            expect(count).to_have_text('1 本圖集')
            expect(results).to_have_count(1)
            expect(results).to_have_attribute('data-navigator-item', book)

            tab.goto(browse_url)
            open_album_filters(tab)
            topic.select_option('topics=Browser topic')
            tab.get_by_role('button', name='套用篩選').click()
            expect(topic).to_have_value('topics=Browser topic')
            expect(count).to_have_text('1 本圖集')
            expect(results).to_have_count(1)
            expect(results).to_have_attribute('data-navigator-item', book)
            assert not errors
    finally:
        server.shutdown()
        thread.join()
