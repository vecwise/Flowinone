from datetime import datetime, timedelta, timezone

from sqlalchemy import text

from src.flowinone.catalog import home_cache, home_discovery, smart_collections
from src.flowinone.catalog.browse import CatalogService
from src.flowinone.catalog.collection_candidates import CollectionCandidateService
from src.flowinone.catalog.collections import get_collection
from src.flowinone.catalog.home_discovery import HomeDiscoveryService
from src.flowinone.catalog.query import CatalogQuery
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
