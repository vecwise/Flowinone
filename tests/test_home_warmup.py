"""A worker's aggregates are reused by another process and never widen scope."""
from dataclasses import replace

from sqlalchemy import event, text
from test_home_discovery_engine import discovery_library
from src.flowinone.catalog.aliases import AliasService
from src.flowinone.catalog.classification import ClassificationService
from src.flowinone.catalog.home_cache import load, store, publishing
from src.flowinone.catalog.home_discovery import HomeDiscoveryService
from src.flowinone.catalog.home_warmup import HomeWarmWorker
from src.flowinone.catalog.navigator_warmup import NavigatorWarmWorker
from src.flowinone.catalog.browse import CatalogService
from src.flowinone.catalog.home_preferences import HomePreferenceService
from src.flowinone.catalog.query import CatalogQuery
from src.flowinone.catalog.quick_explore import ROWS, choice_query, count_choices, topic_queries
from src.flowinone.catalog.sync import CatalogSyncService
from src.flowinone.catalog.workbench import bookmark_folder_tree, source_folder_trees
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
    entries=home.entries('nsfw',('eagle',),discovery_limit=24)
    assert entries and all(ids['local-0'] not in e['members'] for e in entries)
    # The persistent hit must not need a media/metadata scope projection.
    monkeypatch.setattr(home,'statistics',lambda *_: (_ for _ in ()).throw(AssertionError('recomputed stats')))
    assert home.entries('nsfw',('eagle',),discovery_limit=24)==entries
    entry=next(e for e in entries if e['key'].startswith('auto-'))
    HomePreferenceService(db).update(entry['key'],'hide',sources=('eagle',))
    # Preference changes must not return the previously prepared visible set.
    with monkeypatch.context() as patch:
        patch.setattr(home,'statistics',HomeDiscoveryService(other).statistics)
        assert entry['key'] not in {e['key'] for e in home.entries('nsfw',('eagle',),discovery_limit=24)}
    CatalogService(db).record_event(ids['eagle-0'],'hide')
    assert worker.context()!=worker.completed
    other.engine.dispose()


def test_publication_is_explicit_and_corrupt_cache_is_a_miss(discovery_library):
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


def test_large_home_serves_shell_before_preparing_shelves(discovery_library, monkeypatch):
    _, client, db, _ = discovery_library
    monkeypatch.setattr(CatalogService, 'has_large_inventory', lambda self: True)
    path = '/home/nsfw/'
    assert b'data-load-fragment="home-shelves"' in client.get(path).data
    with db.engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM home_discovery_cache WHERE namespace='entries'")).scalar() == 0

    response = client.get(path, headers={'X-Flowinone-Fragment': 'home-shelves'})
    assert response.status_code == 200
    assert b'data-browse-fragment="home-shelves"' in response.data
    assert b'data-home-entry=' in response.data
    assert b'data-load-fragment="home-shelves"' not in client.get(path).data


def test_prepared_navigator_reuses_exact_counts_and_refreshes_after_sync(discovery_library, monkeypatch):
    _, _, db, ids = discovery_library
    monkeypatch.setattr('src.flowinone.catalog.navigator_warmup.is_eagle_available', lambda: True)
    query = CatalogQuery.create(mode='nsfw', sources=['local'])
    worker = NavigatorWarmWorker(db)
    assert worker.warm_once()
    assert not worker.warm_once()
    other = ResourceDatabase(db.path, migrate=False)
    service = CatalogService(other)
    statements = []

    def capture(_conn, _cursor, statement, *_args):
        statements.append(statement)

    event.listen(other.engine, 'before_cursor_execute', capture)
    payload = service.list(query)
    assert payload['total_estimate'] == 6
    assert service.quick_explore_choices(choice_query(query, 'tags'), 'tags')
    for _tag, topic in topic_queries(query, payload['facets']):
        assert service.list(topic, include_items=False, include_facets=False)['total_estimate'] > 0
    assert not any('COUNT(DISTINCT i.id)' in sql or 'GROUP BY source_kind' in sql or 'FROM matches c' in sql
                   for sql in statements)

    favorite = replace(query, favorite=True)
    assert service.list(favorite)['total_estimate'] == 0
    revision = service.catalog_revision()
    service.record_event(ids['local-0'], 'favorite')
    service.record_event(ids['local-0'], 'open')
    assert service.catalog_revision() == revision and not worker.warm_once()
    assert service.list(favorite)['total_estimate'] == 1
    assert service.list(replace(query, unviewed=True))['total_estimate'] == 5

    def sync_local(sync, conn):
        sync._upsert(conn, identity_key='resynced', source_kind='local', source_key='resynced',
                     item_type='video', title='Resynced NSFW item', tags=[('nsfw', 'local')])
        return 1

    monkeypatch.setattr(CatalogSyncService, '_sync_local', sync_local)
    assert CatalogSyncService(db).sync(('local',))['local']['status'] == 'complete'
    assert service.catalog_revision() != revision
    assert service.list(query)['total_estimate'] == 1
    assert worker.warm_once()
    other.engine.dispose()


def test_prepared_video_page_keeps_pagination_and_live_personal_state(discovery_library, monkeypatch):
    _, _, db, _ = discovery_library
    monkeypatch.setattr('src.flowinone.catalog.navigator_warmup.is_eagle_available', lambda: True)
    query = CatalogQuery.create(mode='nsfw', channel='video', limit=2)
    cold = CatalogService(db).list(query)
    assert cold['next_cursor']
    assert NavigatorWarmWorker(db).warm_once()

    other = ResourceDatabase(db.path, migrate=False)
    service = CatalogService(other)
    statements = []

    def capture(_conn, _cursor, statement, *_args):
        statements.append(statement)

    event.listen(other.engine, 'before_cursor_execute', capture)
    try:
        page = service.list(query)
        assert page['items'] == cold['items']
        assert page['next_cursor'] == cold['next_cursor']
        assert any('json_each(?) prepared CROSS JOIN catalog_items' in sql for sql in statements)
        next_page = service.list(replace(query, cursor=page['next_cursor']))
        assert {item['id'] for item in next_page['items']}.isdisjoint(item['id'] for item in page['items'])

        item = page['items'][0]
        service.record_event(item['id'], 'favorite')
        statements.clear()
        assert service.list(query)['items'][0]['favorite']
        assert any('json_each(?) prepared CROSS JOIN catalog_items' in sql for sql in statements)

        service.record_event(item['id'], 'hide')
        statements.clear()
        assert all(result['id'] != item['id'] for result in service.list(query)['items'])
        assert not any('json_each(?) prepared CROSS JOIN catalog_items' in sql for sql in statements)
    finally:
        other.dispose()


def test_video_facets_share_only_matching_explore_counts(discovery_library):
    _, _, db, ids = discovery_library
    with db.write_transaction() as conn:
        video = CatalogSyncService(db)._upsert(
            conn, identity_key='alias-video', source_kind='local', source_key='alias-video',
            item_type='video', title='Alias video', original_url='https://www.example.test:443/video',
            tags=[(label, 'local') for label in ('NSFW', 'Studio', 'Studio alias', 'source:technical')],
        )
        conn.execute(text('INSERT INTO catalog_album_members VALUES(:album,:member)'),
                     {'album': ids['eagle-0'], 'member': ids['eagle-4']})
    AliasService(db).save('tag', 'Studio alias', 'Studio')
    AliasService(db).save('people', 'Person alias', 'Person')
    classification = ClassificationService(db)
    classification.update(ids['eagle-0'], {'people': ['Person alias'], 'country': ['日本']})
    classification.update(video, {'people': ['Person', 'Person alias'], 'country': ['台灣']})
    service = CatalogService(db)
    query = CatalogQuery.create(mode='nsfw', channel='video')
    expected_page = service.list(query)
    choices = {field: count_choices(service, query, field) for field, _ in ROWS}
    assert dict(choices['tags'])['Studio'] == 3
    assert 'source:technical' not in dict(choices['tags'])
    assert dict(choices['people']) == {'Person': 2}
    assert dict(choices['country']) == {'台灣': 1, '日本': 1}
    assert dict(choices['site_domain']) == {'example.test': 1}
    service._browse_cache.clear()
    assert service.list(query, include_explore_choices=True) == expected_page
    key, revision = service._navigator_cache_context(query)
    for field, values in choices.items():
        assert service._browse_cache.get_explore_choices(key + ':explore=' + field, revision) == values

    service._browse_cache.clear()
    filtered = replace(query, attribute=('country=日本',))
    assert service.list(filtered, include_explore_choices=True)['total_estimate'] == 1
    assert service._browse_cache.get_explore_choices(key + ':explore=country', revision) == choices['country']
    assert service._browse_cache.get_explore_choices(key + ':explore=site_domain', revision) is None
    assert service.quick_explore_choices(filtered, 'site_domain') == ()


def test_prepared_video_folders_match_live_counts_and_topology(discovery_library, monkeypatch, tmp_path):
    _, _, db, _ = discovery_library
    folders = {'parent': {'name': 'Eagle Parent'}, 'child': {'name': 'Child', 'parent_id': 'parent'}}
    monkeypatch.setattr('src.flowinone.catalog.folders.eagle_folders', lambda _db: ('legacy', folders))
    monkeypatch.setattr('src.flowinone.catalog.navigator_warmup.is_eagle_available', lambda: True)
    monkeypatch.setattr('src.flowinone.config.DB_route_external', str(tmp_path))
    query = CatalogQuery.create(mode='nsfw', channel='video')
    monkeypatch.setattr('src.flowinone.catalog.navigator_warmup._common_queries', lambda _: (query,))
    sync = CatalogSyncService(db)
    with db.write_transaction() as conn:
        saved = sync._upsert(conn, identity_key='book-video', source_kind='bookmarks', source_key='book-video',
                             item_type='web_page', title='Chrome video', original_url='https://youtu.be/example',
                             metadata={'folder_path': 'Bookmarks Bar / hin / Videos'})
        sync._upsert(conn, identity_key='eagle-video', source_kind='eagle', source_key='eagle-video',
                     item_type='video', title='Eagle video', metadata={'folders': ['parent', 'child']},
                     tags=[('nsfw', 'eagle')])
        sync._upsert(conn, identity_key='local-video', source_kind='local', source_key='local-video',
                     item_type='video', title='Local video', source_path='Videos/example.mp4',
                     tags=[('nsfw', 'local')])

    bookmarks = bookmark_folder_tree(db, mode='nsfw', media='video')
    roots = CatalogService(db).folder_children(context=query)
    sources = source_folder_trees(db, query, eagle_allowed=True)
    assert bookmarks[0]['count'] == roots[0]['count'] == 1
    assert sources[0][0]['count'] == sources[1][0]['count'] == 1
    assert NavigatorWarmWorker(db).warm_once()

    other = ResourceDatabase(db.path, migrate=False)
    statements = []

    def capture(_conn, _cursor, statement, *_args):
        statements.append(statement)

    event.listen(other.engine, 'before_cursor_execute', capture)
    try:
        service = CatalogService(other)
        assert bookmark_folder_tree(other, mode='nsfw', media='video') == bookmarks
        assert service.folder_children(context=query) == roots
        assert source_folder_trees(other, query, eagle_allowed=True) == sources
        assert not any('catalog_origins o' in sql for sql in statements)

        assert bookmark_folder_tree(other, mode='nsfw', media='video', favorite=True) == []
        service.record_event(saved, 'favorite')
        assert bookmark_folder_tree(other, mode='nsfw', media='video', favorite=True) == bookmarks
        assert source_folder_trees(other, query, eagle_allowed=False)[1:] == ([], False)
        folders['child']['name'] = 'Renamed'
        assert source_folder_trees(other, query, eagle_allowed=True)[1][0]['children'][0]['name'] == 'Renamed'

        service.record_event(saved, 'hide')
        assert bookmark_folder_tree(other, mode='nsfw', media='video') == []
        assert service.folder_children(context=query) == []
    finally:
        other.dispose()
