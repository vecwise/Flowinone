"""Website metrics remain truthful across source sync, paging, and fetch failures."""
import json

import pytest
from bs4 import BeautifulSoup
from sqlalchemy import text

from run import create_app
from src.flowinone.catalog.browse import CatalogService
from src.flowinone.catalog.query import CatalogQuery
from src.flowinone.catalog.sync import CatalogSyncService
from src.flowinone.catalog.web_metrics import (
    WebMetricsService, annotation_snapshot, bind_album, bind_origin,
    count_value, website_target,
)
from src.flowinone.catalog.web_metrics_fetch import jsonld_views
from src.flowinone.resource_library.database import get_resource_database
from src.flowinone.resource_library.jobs import JobQueue
from src.flowinone.resource_library.worker import ResourceWorker


@pytest.fixture
def db(tmp_path):
    return get_resource_database(tmp_path / 'metrics.db')


def add(db, name, *, url='https://example.com/work/one', views=None, source='local', fetched=None):
    description = json.dumps({'url': url, 'statistics': {'viewCount': views}, 'fetchedAt': fetched})
    with db.write_transaction() as conn:
        return CatalogSyncService(db)._upsert(conn, identity_key=name, source_kind=source,
            source_key=name, title='Reference ' + name, item_type='image', original_url=url,
            description=description, captured_at='2026-01-01')


@pytest.mark.parametrize('value,expected', [(0, 0), ('1,234', 1234), (False, None), (-1, None),
    (None, None), ('1.2M', None), (2.5, None), (2**63, None), ('9'*100, None)])
def test_counts_are_exact_and_missing_is_not_zero(value, expected):
    assert count_value(value) == expected


def test_annotation_reads_current_work_not_related_or_thumbnail():
    raw = {'fetchedAt': '2026-01-01T00:00:00Z', 'metadata': {
        'url': 'https://clips.test/abc/video/title', 'statistics': {'viewCount': 0},
        'relatedVideos': [{'viewCount': 999999}], 'thumbnailUrl': 'https://cdn.example/thumb.jpg'}}
    target, views, observed = annotation_snapshot(json.dumps(raw), 'https://img.example/image.jpg')
    assert views == 0 and observed == '2026-01-01T00:00:00+00:00'
    assert target == website_target('https://clips.test/abc/video/other-title')
    raw['metadata'].pop('statistics')
    assert annotation_snapshot(json.dumps(raw))[1] is None
    assert annotation_snapshot('{broken', 'https://cdn.example/image.jpg') is None
    assert annotation_snapshot(json.dumps({'url': []})) is None
    assert website_target('https://user:pass@example.com/work') is None


def test_youtube_aliases_share_work_identity():
    assert website_target('https://youtu.be/abcdefghijk?si=tracking') == website_target('https://www.youtube.com/watch?v=abcdefghijk')
    assert website_target('https://www.youtube.com/shorts/abcdefghijk') == website_target('https://www.youtube.com/watch?v=abcdefghijk')
    assert website_target('https://www.youtube.com/playlist?list=abc') is None
    assert website_target('https://www.gallery.test/galleries/old-slug-123/')[0] == website_target('https://gallery.test/galleries/new-slug-123/')[0]
    assert website_target('https://www.members.test/videos/123/old/')[0] == website_target('https://members.test/videos/123/new/')[0]


def test_views_sort_unknown_last_stable_paging_and_source_scope(db):
    ids = [add(db, 'a', views=120), add(db, 'b', url='https://example.com/work/two', views=120),
           add(db, 'c', url='https://example.com/work/zero', views=0),
           add(db, 'd', url='https://example.com/work/unknown')]
    service = CatalogService(db)
    service.record_event(ids[-1], 'open')
    query = CatalogQuery.create(sources=['local'], sort='website_views', limit=1)
    seen = []
    while True:
        page = service.list(query)
        assert page['website_metrics_known'] == 3
        seen.extend(item['id'] for item in page['items'])
        if not page['next_cursor']:
            break
        query = CatalogQuery.create(**{**query.public_dict(), 'cursor': page['next_cursor']})
    assert seen[:2] == sorted(ids[:2])
    assert seen[2:] == ids[2:]
    # Add a higher count to an independent origin on the same item.
    with db.write_transaction() as conn:
        other = CatalogSyncService(db)._upsert(conn, identity_key='d', source_kind='bookmarks', source_key='bm',
            title='Shared', item_type='image', original_url='https://example.com/elsewhere',
            description=json.dumps({'views': 9999}))
    assert other == ids[-1]
    assert service.list(CatalogQuery.create(sources=['local'], sort='website_views'))['items'][-1]['id'] == ids[-1]
    assert service.list(CatalogQuery.create(sources=['bookmarks'], sort='website_views'))['items'][0]['website_metrics']['view_count'] == 9999


def test_shared_gallery_is_not_summed_and_album_requires_same_work(db):
    a, b = add(db, 'a', views=23, source='eagle'), add(db, 'b', views=23, source='eagle')
    with db.write_transaction() as conn:
        album = CatalogSyncService(db)._upsert(conn, identity_key='album', source_kind='eagle',
            source_key='folder:lib:one', title='Album', item_type='album')
        conn.execute(text('INSERT INTO catalog_album_members VALUES(:album,:member)'),
                     [{'album': album, 'member': a}, {'album': album, 'member': b}])
        bind_album(conn, album)
        assert conn.execute(text('SELECT COUNT(*) FROM catalog_web_metrics')).scalar() == 1
        assert conn.execute(text('SELECT view_count FROM catalog_web_metrics')).scalar() == 23
        assert conn.execute(text('SELECT COUNT(*) FROM catalog_metric_links')).scalar() == 3
        origin = conn.execute(text('SELECT id FROM catalog_origins WHERE catalog_item_id=:id'), {'id': b}).scalar()
        bind_origin(conn, origin, json.dumps({'views': 100}), 'https://example.com/different')
        bind_album(conn, album)
        assert conn.execute(text('SELECT COUNT(*) FROM catalog_metric_links l JOIN catalog_origins o ON o.id=l.origin_id WHERE o.catalog_item_id=:id'), {'id': album}).scalar() == 0


def test_refresh_failure_unknown_and_reimport_preserve_last_good_value(db):
    item = add(db, 'snapshot', views=25, fetched='2026-01-01T00:00:00Z')
    target = website_target('https://example.com/work/one')[0]
    service = WebMetricsService(db)
    service.refresh(target, fetcher=lambda _: (100, 'web_jsonld'))
    service.import_saved()
    def failure(_):
        raise RuntimeError('HTTP 403')
    with pytest.raises(RuntimeError):
        service.refresh(target, fetcher=failure)
    with db.engine.connect() as conn:
        row = conn.execute(text('SELECT * FROM catalog_web_metrics')).mappings().one()
        assert row['view_count'] == 100 and row['status'] == 'error'
        assert row['provenance'] == 'web_jsonld' and row['observed_at']
    service.refresh(target, fetcher=lambda _: (None, 'web_jsonld'))
    with db.engine.connect() as conn:
        row = conn.execute(text('SELECT * FROM catalog_web_metrics')).mappings().one()
        assert row['view_count'] == 100 and row['status'] == 'unsupported'


def test_backfill_uses_source_annotation_and_is_idempotent(db):
    item = add(db, 'photo', url='https://cdn.example/image.jpg', source='eagle')
    raw = json.dumps({'galleryUrl': 'https://www.gallery.test/galleries/sample-123/', 'views': 123})
    with db.write_transaction() as conn:
        conn.execute(text('UPDATE catalog_metadata_inputs SET raw_description=:raw WHERE catalog_item_id=:id'), {'raw': raw, 'id': item})
    service = WebMetricsService(db)
    assert service.import_saved()['works_with_views'] == 1
    assert service.import_saved()['works_with_views'] == 1
    with db.engine.connect() as conn:
        row = conn.execute(text('SELECT * FROM catalog_web_metrics')).mappings().one()
        assert row['view_count'] == 123 and row['observed_at'] is None


def test_enqueue_deduplicates_work_respects_ttl_and_dispatches_worker(db, monkeypatch):
    ids = [add(db, 'a', views=123), add(db, 'b', views=123)]
    query = CatalogQuery.create(sources=['local'])
    service = WebMetricsService(db)
    jobs = service.enqueue(ids, query)
    assert len(jobs) == 1
    assert service.enqueue(ids, query)[0]['id'] == jobs[0]['id']
    calls = []
    monkeypatch.setattr('src.flowinone.catalog.web_metrics_fetch.fetch_views', lambda url: (calls.append(url) or 456, 'web_jsonld'))
    assert ResourceWorker(db, max_workers=1).run_until_idle() == 1
    assert len(calls) == 1 and JobQueue(db).get(jobs[0]['id'])['status'] == 'complete'
    assert service.enqueue(ids, query) == []
    assert service.enqueue(ids, query, force=True)[0]['status'] == 'pending'
    assert service.enqueue(ids, CatalogQuery.create(sources=['resources']), force=True) == []


def test_jsonld_uses_watch_action_and_does_not_take_related_counts():
    data = {'@type': 'VideoObject', 'url': 'https://example.com/video',
        'interactionStatistic': [
            {'interactionType': {'@type': 'LikeAction'}, 'userInteractionCount': 999},
            {'interactionType': {'@type': 'WatchAction'}, 'userInteractionCount': 0}],
        'relatedVideos': [{'viewCount': 50000}]}
    html = '<script type="application/ld+json">' + json.dumps(data) + '</script>'
    assert jsonld_views(html, 'https://example.com/video') == 0
    assert jsonld_views(html, 'https://example.com/different') is None
    data.pop('url')
    html = '<script type="application/ld+json">' + json.dumps([data, data]) + '</script>'
    assert jsonld_views(html, 'https://example.com/video') is None


def test_site_adapters_ignore_related_counts_and_wrong_redirects(monkeypatch):
    from src.flowinone.catalog import web_metrics_fetch as fetch
    monkeypatch.setattr(fetch, 'validate_public_http_url', lambda _: None)
    url = 'https://www.gallery.test/galleries/sample-123/'
    html = b'<div class="related"><span class="views">99999</span></div><span class="info-views">Views: 1,234</span>'
    monkeypatch.setattr(fetch._HTTP, 'fetch_bytes', lambda *a, **k: (html, 'text/html', url))
    assert fetch.fetch_views(url) == (1234, 'web_gallery')
    monkeypatch.setattr(fetch._HTTP, 'fetch_bytes', lambda *a, **k: (html, 'text/html', 'https://www.gallery.test/galleries/other-456/'))
    assert fetch.fetch_views(url)[0] is None


def test_video_adapter_only_extracts_metadata(monkeypatch):
    from src.flowinone.catalog import web_metrics_fetch as fetch
    import yt_dlp
    monkeypatch.setattr(fetch, 'validate_public_http_url', lambda _: None)
    options_seen = {}
    class Downloader:
        def __init__(self, options):
            options_seen.update(options)
        def __enter__(self):
            return self
        def __exit__(self, *args):
            pass
        def extract_info(self, url, download):
            assert download is False
            return {'view_count': 0, 'like_count': 999}
    monkeypatch.setattr(yt_dlp, 'YoutubeDL', Downloader)
    assert fetch.fetch_views('https://www.youtube.com/watch?v=abcdefghijk') == (0, 'yt_dlp')
    assert options_seen['skip_download'] and options_seen['noplaylist']


def test_html_menu_search_default_legacy_urls_and_scoped_refresh(db, monkeypatch):
    monkeypatch.setattr('src.flowinone.catalog.blueprint.is_eagle_available', lambda: False)
    monkeypatch.setattr('src.flowinone.web.common.compute_feature_flags', lambda: {})
    item = add(db, 'one', views=123)
    client = create_app({'TESTING': True, 'FLOWINONE_RESOURCE_DB_PATH': str(db.path),
        'FLOWINONE_CATALOG_SYNC_INLINE': False, 'FLOWINONE_RESOURCE_LINK_THUMBNAILS': False}).test_client()
    plain = BeautifulSoup(client.get('/navigator/?source=local&mode=nsfw').data, 'html.parser')
    assert [node['value'] for node in plain.select('[data-catalog-sort] option')] == [
        'daily', 'recently_added', 'website_views', 'recently_viewed', 'most_viewed', 'personalized', 'title', 'random',
    ]
    search = BeautifulSoup(client.get('/navigator/?source=local&mode=nsfw&q=Reference').data, 'html.parser')
    assert search.select_one('[data-catalog-sort] option[selected]')['value'] == 'relevance'
    assert client.get('/api/catalog/items?source=local&mode=nsfw&q=Reference').json['query']['sort'] == 'relevance'
    for legacy in ['newest', 'most_viewed', 'recently_viewed', 'favorites']:
        assert client.get('/navigator/?source=local&mode=nsfw&sort=' + legacy).status_code == 200
    page = BeautifulSoup(client.get('/navigator/?source=local&mode=nsfw&sort=website_views').data, 'html.parser')
    assert '123' in page.select_one('.gallery-website-views').get_text()
    form = page.select_one('[data-website-metrics] form')
    response = client.post(form['action'], data={'item_id': item,
        'csrf_token': form.select_one('[name=csrf_token]')['value'],
        'return_to': '/navigator/?source=local&mode=nsfw&sort=website_views'}, follow_redirects=True)
    assert response.status_code == 200 and '已排入 1 個作品' in response.get_data(as_text=True)
    assert client.post(form['action'], data={'item_id': item}).status_code == 403
