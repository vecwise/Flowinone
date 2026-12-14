from datetime import datetime, timedelta, timezone
import sqlite3

from flask import template_rendered
from sqlalchemy import event, text

from src.flowinone.catalog import home_cache, home_discovery, smart_collections
from src.flowinone.catalog.browse import CatalogService
from src.flowinone.catalog.collection_candidates import CollectionCandidateService
from src.flowinone.catalog.collections import get_collection
from src.flowinone.catalog.home_discovery import HomeDiscoveryService
from src.flowinone.catalog.home_warmup import HomeWarmWorker
from src.flowinone.catalog.navigator_warmup import NavigatorWarmWorker
from src.flowinone.catalog.query import CatalogQuery
from src.flowinone.catalog.quick_explore import ROWS, choice_query, topic_queries
from src.flowinone.catalog.smart_collections import SmartCollectionService, empty_rules
from src.flowinone.resource_library.database import ResourceDatabase
from test_home_discovery_engine import discovery_library


def test_legacy_statistics_survive_restart_and_roll_the_recent_count(discovery_library, monkeypatch):
    _, _, db, _ = discovery_library

    class Clock(datetime):
        current = datetime(2026, 11, 20, 12, tzinfo=timezone.utc)

        @classmethod
        def now(cls, tz=None):
            return cls.current.astimezone(tz)

    monkeypatch.setattr(home_discovery, 'datetime', Clock)
    monkeypatch.setattr(home_cache, 'datetime', Clock)
    monkeypatch.setattr(smart_collections, 'datetime', Clock)
    with db.write_transaction() as conn:
        conn.execute(text('UPDATE catalog_items SET captured_at=:date'),
                     {'date': (Clock.current - timedelta(days=6)).isoformat()})
        CatalogService.mark_browse_data_changed(db, connection=conn)
    collection = get_collection('h-all')
    moving = SmartCollectionService(db).save('Recent', 'h', '', {**empty_rules(), 'relative_days': 6})
    sources = ('local',)
    service = HomeDiscoveryService(db)
    original = service.statistics(collection, sources)
    query = CatalogQuery.create(mode='h', sources=sources, target='collection:h-all', presentation='works')
    key, revision = service.catalog._browse_cache_context(query)
    assert original['new_count'] == 6
    with home_cache.publishing():
        home_cache.store(db, 'statistics', (key, revision, Clock.current.date().isoformat()),
                         {**original, 'members': sorted(original['members'])})
        assert service.statistics(moving, sources)['count'] == 6

    Clock.current += timedelta(days=2)
    other = ResourceDatabase(db.path, migrate=False)
    try:
        restarted = HomeDiscoveryService(other)
        assert restarted.statistics(moving, sources)['count'] == 0

        def unexpected_scan(*_args):
            raise AssertionError('stable membership was rebuilt')

        monkeypatch.setattr(restarted, '_compute_statistics', unexpected_scan)
        with home_cache.publishing():
            assert restarted.statistics(collection, sources) == {**original, 'new_count': 0}
    finally:
        other.dispose()
    later = ResourceDatabase(db.path, migrate=False)
    try:
        reader = HomeDiscoveryService(later)
        monkeypatch.setattr(reader, '_compute_statistics', unexpected_scan)
        assert reader.statistics(collection, sources) == {**original, 'new_count': 0}
        Clock.current -= timedelta(days=2)
        assert reader.statistics(collection, sources) == original
    finally:
        later.dispose()


def test_candidate_cache_is_only_published_on_a_miss(discovery_library, monkeypatch):
    _, _, db, _ = discovery_library
    service = CollectionCandidateService(db)
    candidates = service.list('h')
    assert candidates
    with home_cache.publishing():
        assert service.list('h') == candidates
    assert home_cache.load(db, 'candidates', service.context('h'))
    other = ResourceDatabase(db.path, migrate=False)
    try:
        loaded = CollectionCandidateService(other)

        def unexpected_write(*_args):
            raise AssertionError('re-published persisted candidates')

        monkeypatch.setattr(home_cache, 'store', unexpected_write)
        with home_cache.publishing():
            assert loaded.list('h') == candidates
            assert loaded.list('h') == candidates
    finally:
        other.dispose()


def test_cache_prunes_only_the_written_namespace_group(discovery_library, monkeypatch):
    _, _, db, _ = discovery_library
    monkeypatch.setattr(home_cache, 'MAX_CACHE_ROWS', 2)
    with home_cache.publishing():
        home_cache.store(db, 'statistics', ('revision', 1), {'count': 1})
        home_cache.store(db, 'navigator:total', ('revision', 1), 1)
        home_cache.store(db, 'statistics', ('revision', 2), {'count': 2})
        home_cache.store(db, 'statistics', ('revision', 3), {'count': 3})
        home_cache.store(db, 'navigator:total', ('revision', 2), 2)
    assert home_cache.load(db, 'statistics', ('revision', 1)) is None
    assert home_cache.load(db, 'statistics', ('revision', 2)) == {'count': 2}
    assert home_cache.load(db, 'statistics', ('revision', 3)) == {'count': 3}
    assert home_cache.load(db, 'navigator:total', ('revision', 1)) == 1
    assert home_cache.load(db, 'navigator:total', ('revision', 2)) == 2


def test_publication_batches_prune_scans_and_skips_noop_updates(discovery_library, monkeypatch):
    _, _, db, _ = discovery_library
    monkeypatch.setattr(home_cache, 'PRUNE_BATCH_ROWS', 3)
    calls = []
    prune = home_cache._prune

    def record_prune(conn, navigator):
        calls.append(navigator)
        prune(conn, navigator)

    monkeypatch.setattr(home_cache, '_prune', record_prune)
    with home_cache.publishing():
        home_cache.store(db, 'statistics', ('first',), 1)
        home_cache.store(db, 'statistics', ('first',), 1)
        home_cache.store(db, 'statistics', ('second',), 2)
        assert not calls
        assert home_cache.load(db, 'statistics', ('second',)) == 2
        home_cache.store(db, 'statistics', ('third',), 3)
        assert calls == [False]
        home_cache.store(db, 'navigator:total', ('first',), 1)
    assert calls == [False, True]


def test_existing_navigator_revision_defers_missing_aggregates(discovery_library, monkeypatch):
    _, _, db, _ = discovery_library
    primary = CatalogQuery.create(mode='h', channel='video')
    secondary = CatalogQuery.create(mode='h', channel='video', sources=('local',))
    monkeypatch.setattr('src.flowinone.catalog.navigator_warmup.is_eagle_available', lambda: True)
    monkeypatch.setattr('src.flowinone.catalog.navigator_warmup._common_queries', lambda _: (primary, secondary))
    catalog = CatalogService(db, eagle_allowed=True)
    primary_context = catalog._navigator_cache_context(primary)
    secondary_context = catalog._navigator_cache_context(secondary)
    expected = catalog.list(secondary)
    with home_cache.publishing():
        catalog.facets(primary)

    def unexpected_payload(*_args, **_kwargs):
        raise AssertionError('Worker loaded or rebuilt an aggregate')

    assert home_cache.has(db, 'navigator:facets', primary_context)
    with monkeypatch.context() as patch:
        patch.setattr(CatalogService, 'list', unexpected_payload)
        patch.setattr(home_cache, 'load', unexpected_payload)
        assert NavigatorWarmWorker(db).warm_once()
    assert not home_cache.has(db, 'navigator:total', primary_context)
    assert not home_cache.has(db, 'navigator:total', secondary_context)
    assert home_cache.load(db, 'navigator:page', primary_context) is None
    assert home_cache.load(db, 'navigator:page', secondary_context) is None
    assert catalog.list(secondary) == expected


def test_prepared_revision_survives_eviction_of_aggregate_keys(discovery_library, monkeypatch):
    _, _, db, _ = discovery_library
    primary = CatalogQuery.create(mode='h', channel='video')
    monkeypatch.setattr('src.flowinone.catalog.navigator_warmup.is_eagle_available', lambda: True)
    monkeypatch.setattr('src.flowinone.catalog.navigator_warmup._common_queries', lambda _: (primary,))
    assert NavigatorWarmWorker(db).warm_once()
    with db.write_transaction() as conn:
        conn.execute(text("DELETE FROM home_discovery_cache WHERE namespace!='navigator:revision'"))
    assert home_cache.has(db, 'navigator:revision', (CatalogService(db).catalog_revision(),))

    def unexpected_payload(*_args, **_kwargs):
        raise AssertionError('Worker tried to rebuild evicted aggregates')

    monkeypatch.setattr(CatalogService, 'list', unexpected_payload)
    assert NavigatorWarmWorker(db).warm_once()


def test_home_warmup_defers_missing_entries_for_a_prepared_revision(discovery_library, monkeypatch):
    _, client, db, _ = discovery_library
    catalog = CatalogService(db)
    anchor = CatalogQuery.create(mode='h', sources=('local',))
    with home_cache.publishing():
        home_cache.store(db, 'navigator:total', catalog._navigator_cache_context(anchor), 6)

    def unexpected_entries(*_args, **_kwargs):
        raise AssertionError('Worker rebuilt a missing home page')

    with monkeypatch.context() as patch:
        patch.setattr(HomeDiscoveryService, 'entries', unexpected_entries)
        assert HomeWarmWorker(db).warm_once()
    with db.engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM home_discovery_cache WHERE namespace='entries'")).scalar() == 0

    first = client.get('/home/h/')
    assert first.status_code == 200
    assert b'collection-home' in first.data
    with db.engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM home_discovery_cache WHERE namespace='entries'")).scalar() == 1

    def unexpected_stats(*_args, **_kwargs):
        raise AssertionError('Web rebuilt the visited page')

    monkeypatch.setattr(HomeDiscoveryService, 'statistics', unexpected_stats)
    assert client.get('/home/h/').status_code == 200


def test_video_visit_publishes_folder_caches_skipped_by_worker(discovery_library, monkeypatch):
    app, client, db, _ = discovery_library
    primary = CatalogQuery.create(mode='h', channel='video')
    monkeypatch.setattr('src.flowinone.catalog.navigator_warmup.is_eagle_available', lambda: True)
    monkeypatch.setattr('src.flowinone.catalog.navigator_warmup._common_queries', lambda _: (primary,))
    catalog = CatalogService(db, eagle_allowed=True)
    page_context = catalog._navigator_cache_context(primary)
    with home_cache.publishing():
        home_cache.store(db, 'navigator:revision', (catalog.catalog_revision(),), True)
        tags = catalog.quick_explore_choices(choice_query(primary, 'tags'), 'tags')
    catalog._browse_cache.clear()

    def folder_cache_names():
        with db.engine.connect() as conn:
            return set(conn.execute(text('''SELECT namespace FROM home_discovery_cache
                WHERE namespace IN ('navigator:bookmark_roots','navigator:bookmark_tree','navigator:source_trees')
            ''')).scalars())

    assert NavigatorWarmWorker(db).warm_once()
    assert not folder_cache_names()
    assert home_cache.load(db, 'navigator:page', page_context) is None
    assert not home_cache.has(db, 'navigator:facets', page_context)
    assert not home_cache.has(db, 'navigator:total', page_context)
    assert home_cache.load(db, 'navigator:explore', (page_context[0]+':explore=tags', page_context[1])) == [
        list(option) for option in tags
    ]
    original = CatalogService._compute_facets
    prepared_explore_fields = []

    def capture_facets(self, query, **kwargs):
        if query.channel == 'video':
            prepared_explore_fields.extend(kwargs['explore_fields'])
        return original(self, query, **kwargs)

    monkeypatch.setattr(CatalogService, '_compute_facets', capture_facets)

    rendered = []
    statements = []

    def capture_template(_app, template, context, **_extra):
        if template.name == 'browse.html':
            rendered.append(context)

    def capture_sql(_conn, _cursor, sql, *_extra):
        statements.append(sql)

    event.listen(db.engine, 'before_cursor_execute', capture_sql)
    path = '/navigator/?channel=video&mode=h&ui=workbench'
    try:
        with template_rendered.connected_to(capture_template, app):
            assert client.get(path).status_code == 200
            assert 'WITH live_page AS MATERIALIZED' not in ' '.join(statements)
            assert any('SELECT i.id FROM catalog_items i' in sql and 'ORDER BY' in sql for sql in statements)
            statements.clear()
            assert client.get(path).status_code == 200
            assert not any('SELECT i.id FROM catalog_items i' in sql and 'ORDER BY' in sql for sql in statements)
    finally:
        event.remove(db.engine, 'before_cursor_execute', capture_sql)

    first, second = rendered
    assert [item['id'] for item in first['payload']['items']] == [item['id'] for item in second['payload']['items']]
    assert first['topics'] == second['topics']
    assert first['explore_rows'] == second['explore_rows']
    assert 'tags' not in prepared_explore_fields
    assert home_cache.has(db, 'navigator:facets', page_context)
    assert home_cache.has(db, 'navigator:total', page_context)
    for field, _label in ROWS:
        key, revision = catalog._navigator_cache_context(choice_query(primary, field))
        assert home_cache.has(db, 'navigator:explore', (f'{key}:explore={field}', revision))
    assert home_cache.load(db, 'navigator:page', page_context)
    previews = {row['name']: row['items'] for row in first['topics'] if row['items']}
    assert previews
    for tag, query in topic_queries(primary, first['payload']['facets']):
        assert home_cache.has(db, 'navigator:total', catalog._navigator_cache_context(query))
        if items := previews.get(tag['name']):
            ids = home_cache.load(db, 'navigator:page', catalog._navigator_cache_context(query))
            assert ids[:len(items)] == [item['id'] for item in items]
    assert folder_cache_names() == {
        'navigator:bookmark_roots', 'navigator:bookmark_tree', 'navigator:source_trees',
    }


def test_cold_video_cache_keeps_ids_for_larger_page_sizes(discovery_library):
    _, _, db, _ = discovery_library
    service = CatalogService(db)
    small = CatalogQuery.create(mode='h', channel='video', limit=1)
    larger = CatalogQuery.create(mode='h', channel='video', limit=4)
    expected = service.list(larger)
    with home_cache.on_demand():
        first = service.list(small, prepare_first_page=True)
    assert first['items'] == expected['items'][:1]
    assert first['next_cursor']
    assert service.list(larger) == expected


def test_on_demand_cache_does_not_wait_for_a_catalog_writer(discovery_library):
    _, _, db, _ = discovery_library
    locker = sqlite3.connect(db.path)
    try:
        locker.execute('BEGIN IMMEDIATE')
        with home_cache.on_demand():
            home_cache.store(db, 'entries', ('locked',), [1])
            assert home_cache.load(db, 'entries', ('locked',)) == [1]
        assert not home_cache.has(db, 'entries', ('locked',))
    finally:
        locker.close()
    with home_cache.on_demand():
        home_cache.store(db, 'entries', ('locked',), [1])
    assert home_cache.load(db, 'entries', ('locked',)) == [1]
