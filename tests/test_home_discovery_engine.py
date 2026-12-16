"""Works, stable topic rules and library-specific mode assignment."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import text

from run import create_app
from src.flowinone.catalog.browse import CatalogService
from src.flowinone.catalog.classification import ClassificationService
from src.flowinone.catalog.collection_candidates import CollectionCandidateService
from src.flowinone.catalog.modes import ModeService
from src.flowinone.catalog.query import CatalogQuery
from src.flowinone.catalog.query_params import query_pairs
from src.flowinone.catalog.smart_collections import SmartCollectionService, empty_rules
from src.flowinone.catalog.sync import CatalogSyncService
from src.flowinone.resource_library.database import get_resource_database


@pytest.fixture
def discovery_library(tmp_path, monkeypatch):
    monkeypatch.setattr('src.flowinone.web.common.compute_feature_flags', lambda:{'eagle':False,'chrome':False,'db':False})
    monkeypatch.setattr('src.flowinone.catalog.blueprint.is_eagle_available', lambda:True)
    app = create_app({'TESTING':True,'FLOWINONE_CATALOG_SYNC_INLINE':False,
                      'FLOWINONE_RESOURCE_DB_PATH':str(tmp_path/'home.sqlite3'),
                      'FLOWINONE_RESOURCE_LINK_THUMBNAILS':False})
    db = get_resource_database(tmp_path/'home.sqlite3', migrate=True)
    ids = {}
    with db.write_transaction() as conn:
        for source in ('eagle','local'):
            for i in range(6):
                key = f'{source}-{i}'
                ids[key] = CatalogSyncService(db)._upsert(conn, identity_key=key,source_kind=source,source_key=key,
                    item_type='album' if i<3 else 'video',title=f'Nature {key}',
                    tags=[('nsfw',source),('nature' if i%2 else 'studio',source)],
                    thumbnail_ref='/static/collection_nsfw.svg', captured_at=datetime.now(timezone.utc).isoformat())
        for i in range(4):
            ids[f'page-{i}'] = CatalogSyncService(db)._upsert(conn,identity_key=f'page-{i}',source_kind='eagle',
                source_key=f'page-{i}',item_type='image',title=f'Page {i}',tags=[('nsfw','eagle'),('studio','eagle')])
            conn.execute(text('INSERT INTO catalog_album_members VALUES(:a,:m)'),{'a':ids['eagle-0'],'m':ids[f'page-{i}']})
    for key in ('eagle-0','eagle-1','eagle-2'):
        ClassificationService(db).update(ids[key], {'people':['Artist A'], 'topics':['Portrait']})
    return app,app.test_client(),db,ids


def test_works_are_filtered_before_counts_paging_and_types(discovery_library):
    _,_,db,ids = discovery_library
    catalog = CatalogService(db)
    query = CatalogQuery.create(mode='nsfw',sources=['eagle'],presentation='works',limit=2)
    seen = []
    while True:
        result = catalog.list(query,include_facets=False)
        assert result['total_estimate']==6
        seen.extend(item['id'] for item in result['items'])
        if not result['next_cursor']:
            break
        query = replace(query,cursor=result['next_cursor'])
    assert len(set(seen))==6
    assert catalog.list(replace(query,media='image',cursor=''),include_facets=False)['total_estimate']==0
    assert catalog.list(replace(query,q='Page',cursor=''),include_facets=False)['total_estimate']==4
    assert ('presentation','works') in query_pairs(query)
    catalog.record_event(ids['eagle-0'],'hide')
    assert catalog.list(replace(query,cursor=''),include_facets=False)['total_estimate']==9
    assert catalog.list(CatalogQuery.create(mode='nsfw',sources=['local'],presentation='works'))['total_estimate']==6


@pytest.mark.parametrize('reverse', [False, True])
def test_recency_fragments_keep_works_order_across_tied_dates(discovery_library, reverse):
    _, _, db, ids = discovery_library
    catalog = CatalogService(db)
    date = '2026-11-06'
    with db.write_transaction() as conn:
        conn.execute(text("UPDATE catalog_items SET captured_at=:date, indexed_at=:date"), {'date': date})
        conn.execute(text("UPDATE catalog_items SET captured_at=NULL WHERE id=:id"), {'id': ids['eagle-1']})
        conn.execute(text("UPDATE catalog_items SET captured_at='2026-11-07' WHERE id=:id"), {'id': ids['eagle-2']})
    catalog.record_event(ids['eagle-0'], 'hide')

    tied = sorted(ids[key] for key in ('eagle-1', 'eagle-3', 'eagle-4', 'eagle-5',
                                       'page-0', 'page-1', 'page-2', 'page-3'))
    expected = [ids['eagle-2'], *tied]
    if reverse:
        expected.reverse()
    query = CatalogQuery.create(mode='nsfw', sources=['eagle'], presentation='works', limit=2, reverse=reverse)

    actual = []
    while True:
        result = catalog.list(query, include_facets=False, include_total=False)
        actual.extend(item['id'] for item in result['items'])
        if not result['next_cursor']:
            break
        assert len(actual) < len(expected)
        query = replace(query, cursor=result['next_cursor'])
    assert actual == expected


def test_candidates_can_open_and_keep_live_scopes(discovery_library):
    app,client,db,ids = discovery_library
    service = CollectionCandidateService(db)
    candidates = service.list('nsfw')
    person = next(c.collection for c in candidates if c.kind=='person')
    catalog = CatalogService(db)
    query = CatalogQuery.create(mode='nsfw',sources=['eagle'],target='collection:'+person.key,presentation='works')
    assert catalog.list(query,include_facets=False)['total_estimate']==3
    assert catalog.list(replace(query,sources=('local',)),include_facets=False)['total_estimate']==0
    assert catalog.list(replace(query,mode='general'),include_facets=False)['total_estimate']==0
    assert service.get(person.key).rules['filters']['attribute']==['people=Artist A']
    assert client.get('/collections/'+person.key+'/').status_code==302
    with pytest.raises(LookupError):
        service.get('auto-nsfw-'+'0'*24)
    assert client.get('/api/catalog/items',query_string={'presentation':'works','source':'eagle','mode':'nsfw'}).status_code==200


def test_library_mode_is_bound_to_signature_and_overrides_manual(discovery_library):
    _,_,db,ids = discovery_library
    signature='a'*64
    with db.write_transaction() as conn:
        conn.execute(text("INSERT INTO catalog_sync_state(source_kind,source_signature,status,synced_at) VALUES('eagle',:s,'complete','2026-11-06')"),{'s':signature})
    service=ModeService(db)
    service.set_library_mode(signature,'general')
    # Explicit NSFW tag is a fallback below a confirmed library assignment.
    assert service.resolved(ids['eagle-4'])=='General'
    assert service.resolved(ids['local-4'])=='NSFW'
    with db.write_transaction() as conn:
        conn.execute(text('UPDATE catalog_origins SET metadata_json=:metadata WHERE catalog_item_id=:id'),
                     {'metadata':'{"browse_mode":"music"}','id':ids['eagle-5']})
    assert service.resolved(ids['eagle-5'])=='General'
    ClassificationService(db).update(ids['eagle-0'],{'browse_mode':['NSFW']})
    assert service.resolved(ids['page-0'])=='General'
    ClassificationService(db).update(ids['eagle-4'],{'browse_mode':['NSFW']})
    assert service.resolved(ids['eagle-4'])=='General'
    service.set_library_mode(signature,'')
    assert service.resolved(ids['eagle-4'])=='NSFW'
    service.set_library_mode(signature,'general')
    with db.write_transaction() as conn:
        conn.execute(text("UPDATE catalog_sync_state SET source_signature=:s"),{'s':'b'*64})
    assert service.resolved(ids['eagle-3'])=='NSFW'
    with pytest.raises(ValueError):
        service.set_library_mode(signature,'nsfw')


def test_relative_dates_are_live_and_validated(discovery_library):
    _,_,db,ids=discovery_library
    smart=SmartCollectionService(db)
    entry=smart.save('Recent','nsfw','',{**empty_rules(),'relative_days':30})
    query=CatalogQuery.create(mode='nsfw',target='collection:'+entry.key)
    assert CatalogService(db).list(query)['total_estimate']==12
    with db.write_transaction() as conn:
        conn.execute(text('UPDATE catalog_items SET captured_at=:old,indexed_at=:old WHERE id=:id'),
            {'old':(datetime.now(timezone.utc)-timedelta(days=90)).isoformat(),'id':ids['eagle-3']})
    CatalogService.mark_browse_data_changed(db)
    assert CatalogService(db).list(query)['total_estimate']==11
    with pytest.raises(ValueError):
        smart.validate_rules({**empty_rules(),'relative_days':True})


def test_home_statistics_match_catalog_and_source_intersections(discovery_library):
    from src.flowinone.catalog.home_discovery import HomeDiscoveryService
    _,_,db,ids=discovery_library
    home=HomeDiscoveryService(db)
    for source in ('eagle','local'):
        for entry in home.entries('nsfw',(source,)):
            result=CatalogService(db).list(CatalogQuery.create(mode='nsfw',sources=[source],
                target='collection:'+entry['key'],presentation='works'),include_facets=False)
            assert entry['count']==result['total_estimate']
            assert sum(entry['counts'].values())==entry['count']
    entry=next(c.collection for c in home.candidates.list('nsfw') if c.kind=='person')
    original=home.statistics(entry,('eagle',))
    CatalogService(db).record_event(ids['eagle-0'],'hide')
    changed=home.statistics(entry,('eagle',))['count']
    assert changed==original['count']+3  # Hidden parent releases four matching pages.
    assert changed==CatalogService(db).list(CatalogQuery.create(mode='nsfw',sources=['eagle'],
        target='collection:'+entry.key,presentation='works'))['total_estimate']


def test_home_directory_search_types_and_no_item_cards(discovery_library):
    from bs4 import BeautifulSoup
    _,client,_,_=discovery_library
    page=BeautifulSoup(client.get('/home/nsfw/?source=eagle').data,'html.parser')
    assert page.select_one('#home-featured')
    assert not page.select('[data-navigator-item],.gallery-card')
    assert len(page.select('#global-source-form'))==1
    keys=[c['data-collection'] for c in page.select('[data-collection]')]
    assert len(keys)==len(set(keys))
    directory=BeautifulSoup(client.get('/home/nsfw/collections/?q=Artist&source=eagle').data,'html.parser')
    assert directory.select('[data-collection]')
    assert all('Artist' in card.text for card in directory.select('[data-collection]'))
    empty=BeautifulSoup(client.get('/home/nsfw/?q=missing-topic').data,'html.parser')
    assert not empty.select('[data-collection]') and empty.select_one('.home-empty')
    assert client.get('/home/nsfw/?kind=invalid').status_code==400
    assert client.get('/home/nsfw/?batch=invalid').status_code==400
    local=BeautifulSoup(client.get('/home/nsfw/?q=Artist&source=local').data,'html.parser')
    assert not local.select('[data-collection]')


def test_home_cover_never_borrows_from_an_excluded_origin(discovery_library):
    from src.flowinone.catalog.home_discovery import HomeDiscoveryService
    app,_,db,_=discovery_library
    with db.write_transaction() as conn:
        sync=CatalogSyncService(db)
        item=sync._upsert(conn,identity_key='shared-cover',source_kind='eagle',source_key='cover-eagle',
            item_type='image',title='Shared portrait',tags=[('nsfw','eagle')],thumbnail_ref='/private/eagle-only.png')
        sync._upsert(conn,identity_key='shared-cover',source_kind='resources',source_key='cover-resource',
            item_type='image',title='Shared portrait',detail_uri='https://example.test/shared')
    home=HomeDiscoveryService(db)
    entry=next(e for e in home.entries('nsfw',('resources',)) if e['key']=='nsfw-all')
    assert entry['sample_ids']==[item]
    with app.test_request_context('/home/nsfw/'):
        assert home.covers([entry],('resources',))[entry['key']]==[]


@pytest.mark.parametrize('mode',['nsfw','general','music'])
def test_no_source_copy_precedes_search_and_topic_recovery(discovery_library,monkeypatch,mode):
    from bs4 import BeautifulSoup
    _,client,_,_=discovery_library
    monkeypatch.setattr('src.flowinone.catalog.home_web.current_sources',lambda:())
    monkeypatch.setattr('src.flowinone.web.browse_sources.current_sources',lambda:())
    for path in (f'/home/{mode}/',f'/home/{mode}/collections/?q=missing'):
        page=BeautifulSoup(client.get(path).data,'html.parser')
        empty=page.select_one('.home-empty')
        assert '尚未選擇瀏覽來源' in empty.text
        assert 'Apply／套用來源' in empty.text
        assert '建立 Collection' not in empty.text and 'Eagle' not in empty.text
        assert not page.select('[data-collection]')


def test_refresh_only_offered_when_featured_selection_can_change(discovery_library):
    from src.flowinone.catalog.home_discovery import HomeDiscoveryService
    _,_,db,_=discovery_library
    home=HomeDiscoveryService(db)
    entries=[{'key':f'topic-{i}','label':str(i),'pinned':False,'sort_order':0,
              'kind':'topic','count':3,'content_kind':'video','members':frozenset({i}),
              'new_count':0,'last_visited_at':''} for i in range(6)]
    for pool_size,pin_count in ((1,0),(3,0),(4,0),(4,1),(6,3)):
        pool=[{**entry,'pinned':i<pin_count} for i,entry in enumerate(entries[:pool_size])]
        first,second=(home.shelves(pool,batch=batch) for batch in (0,1))
        changed={e['key'] for e in first['featured']}!={e['key'] for e in second['featured']}
        assert first['refresh_available']==changed
        assert [e['key'] for e in first['featured'][:pin_count]]==[e['key'] for e in second['featured'][:pin_count]]
