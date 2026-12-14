"""A worker's aggregates are reused by another process and never widen scope."""
from sqlalchemy import text
from test_home_discovery_engine import discovery_library
from src.flowinone.catalog.home_cache import load, store, publishing
from src.flowinone.catalog.home_discovery import HomeDiscoveryService
from src.flowinone.catalog.home_warmup import HomeWarmWorker
from src.flowinone.catalog.browse import CatalogService
from src.flowinone.catalog.home_preferences import HomePreferenceService
from src.flowinone.resource_library.database import ResourceDatabase


def test_prepared_home_survives_new_process_and_invalidates(discovery_library, monkeypatch):
    _,_,db,ids=discovery_library
    worker=HomeWarmWorker(db)
    assert worker.warm_once()
    assert not worker.warm_once()
    other=ResourceDatabase(db.path,migrate=False)
    from src.flowinone.catalog.collection_candidates import CollectionCandidateService
    monkeypatch.setattr(CollectionCandidateService,'_build',lambda *_: (_ for _ in ()).throw(AssertionError('rebuilt candidates')))
    home=HomeDiscoveryService(other)
    entries=home.entries('h',('eagle',),discovery_limit=24)
    assert entries and all(ids['local-0'] not in e['members'] for e in entries)
    # The persistent hit must not need a media/metadata scope projection.
    monkeypatch.setattr(home,'statistics',lambda *_: (_ for _ in ()).throw(AssertionError('recomputed stats')))
    assert home.entries('h',('eagle',),discovery_limit=24)==entries
    entry=next(e for e in entries if e['key'].startswith('auto-'))
    HomePreferenceService(db).update(entry['key'],'hide',sources=('eagle',))
    # Preference changes must not return the previously prepared visible set.
    with monkeypatch.context() as patch:
        patch.setattr(home,'statistics',HomeDiscoveryService(other).statistics)
        assert entry['key'] not in {e['key'] for e in home.entries('h',('eagle',),discovery_limit=24)}
    CatalogService(db).record_event(ids['eagle-0'],'hide')
    assert worker.context()!=worker.completed
    other.engine.dispose()


def test_only_worker_publishes_and_corrupt_cache_is_a_miss(discovery_library):
    _,_,db,_=discovery_library
    store(db,'test',('revision',),{'count':3})
    assert load(db,'test',('revision',)) is None
    with publishing():
        store(db,'test',('revision',),{'count':3})
    assert load(db,'test',('revision',))=={'count':3}
    assert load(db,'test',('new-revision',)) is None
    with db.write_transaction() as conn:
        conn.execute(text("UPDATE home_discovery_cache SET payload=x'000102'"))
    assert load(db,'test',('revision',)) is None


def test_stopped_warmup_does_not_publish_partial_home(discovery_library):
    _,_,db,_=discovery_library
    worker=HomeWarmWorker(db);worker.stop()
    assert worker.warm_once() is False
    with db.engine.connect() as conn:
        assert conn.execute(text('SELECT COUNT(*) FROM home_discovery_cache')).scalar()==0
