"""Presentation controls persist without copying or changing source items."""
from bs4 import BeautifulSoup
import pytest
from sqlalchemy import text

from test_home_discovery_engine import discovery_library
from src.flowinone.catalog.collections import get_collection
from src.flowinone.catalog.home_discovery import HomeDiscoveryService
from src.flowinone.catalog.home_preferences import HomePreferenceService
from src.flowinone.catalog.smart_collections import SmartCollectionService
from src.flowinone.resource_library.database import ResourceDatabase


def topic(db):
    return next(c.collection for c in HomeDiscoveryService(db).candidates.list('h') if c.kind=='topic')


def test_pinned_hidden_order_and_cover_follow_scope(discovery_library):
    _,_,db,ids=discovery_library
    entry=topic(db); preferences=HomePreferenceService(db);home=HomeDiscoveryService(db)
    members=home.statistics(entry,('eagle',))['members']
    cover=sorted(members)[-1]
    preferences.update(entry.key,'settings',sources=('eagle',),pinned=True,order=2,cover_item_id=cover)
    for batch in (0,1,9):
        entries=home.entries('h',('eagle',))
        assert home.shelves(entries,batch=batch)['featured'][0]['key']==entry.key
        assert next(e for e in entries if e['key']==entry.key)['sample_ids'][0]==cover
    preferences.update(entry.key,'hide',sources=('eagle',))
    assert entry.key not in {e['key'] for e in home.entries('h',('eagle',))}
    preferences.update(entry.key,'restore',sources=('eagle',))
    assert entry.key in {e['key'] for e in home.entries('h',('eagle',))}
    local_entry=next(e for e in home.entries('h',('local',)) if e['key']==entry.key)
    assert cover not in local_entry['sample_ids']
    assert local_entry['cover_item_id']==cover  # Kept, but not leaked across sources.
    with pytest.raises(ValueError,match='封面'):
        preferences.update(entry.key,'settings',sources=('eagle',),cover_item_id=ids['local-0'])
    with pytest.raises(ValueError):
        preferences.update(entry.key,'settings',sources=('eagle',),order='not-a-number')


def test_save_candidate_is_idempotent_and_preserves_personal_rules(discovery_library):
    _,_,db,_=discovery_library
    entry=topic(db);preferences=HomePreferenceService(db);smart=SmartCollectionService(db)
    preferences.update(entry.key,'pin',sources=('eagle',))
    saved=preferences.save_candidate(entry.key)
    assert preferences.save_candidate(entry.key).key==saved.key
    changed={**saved.rules,'tags':['nature'],'filters':{}}
    smart.save('Edited topic','h','Personal description',changed,key=saved.key)
    assert preferences.save_candidate(entry.key).label=='Edited topic'
    home=HomeDiscoveryService(db)
    entries=home.entries('h',('eagle',))
    assert entry.key not in {e['key'] for e in entries}
    assert next(e for e in entries if e['key']==saved.key)['pinned']
    smart.delete(saved.key)
    assert entry.key in {e['key'] for e in home.entries('h',('eagle',))}
    assert preferences.list('h')[0]['saved_collection_key'] is None


def test_snapshots_survive_revisions_and_remain_empty_when_no_members(discovery_library):
    _,_,db,_=discovery_library
    entry=topic(db);preferences=HomePreferenceService(db)
    preferences.update(entry.key,'pin',sources=('eagle',))
    # Simulate another process; pinned rules do not rely on an in-memory registry.
    other=ResourceDatabase(db.path,migrate=False)
    assert get_collection(entry.key,other).rules==preferences.snapshot(entry.key).rules
    entries=HomeDiscoveryService(other).entries('h',('resources',))
    retained=next(e for e in entries if e['key']==entry.key)
    assert retained['count']==0 and retained['sample_ids']==[]
    assert entry.key not in {e['key'] for e in HomeDiscoveryService(other).entries('non-h',('eagle',))}


def test_csrf_validation_and_safe_return_urls(discovery_library):
    _,client,db,ids=discovery_library
    client.set_cookie('flowinone_browse_mode','h');client.set_cookie('flowinone_browse_sources','eagle')
    entry=topic(db);url='/library/collections/'+entry.key+'/home/'
    assert client.post(url,data={'action':'pin'}).status_code==403
    page=BeautifulSoup(client.get(url).data,'html.parser')
    token=page.select_one('input[name="csrf_token"]')['value']
    response=client.post(url,data={'csrf_token':token,'action':'pin','return_to':'https://example.test/steal'})
    assert response.status_code==303 and response.location.startswith('/library/')
    response=client.post(url,data={'csrf_token':token,'action':'settings','sort_order':'bad'})
    assert response.status_code==400
    page=BeautifulSoup(response.data,'html.parser')
    assert page.select_one('input[name="sort_order"]')['value']=='bad'
    response=client.post(url,data={'csrf_token':token,'action':'settings','sort_order':'0','cover_item_id':ids['local-0']})
    assert response.status_code==400
    assert HomePreferenceService(db).list('h')[0]['cover_item_id'] is None
    assert client.get('/library/collections/home/?mode=invalid').status_code==400
    assert client.get('/library/collections/auto-h-'+'0'*24+'/home/').status_code==404


def test_recent_collection_visits_and_home_do_not_mutate_members(discovery_library):
    _,client,db,_=discovery_library
    client.set_cookie('flowinone_browse_mode','h');client.set_cookie('flowinone_browse_sources','eagle')
    entry=topic(db)
    with db.engine.connect() as conn:
        before=conn.execute(text('SELECT count(*) FROM catalog_items')).scalar()
    assert client.get('/collections/'+entry.key+'/').status_code==302
    entries=HomeDiscoveryService(db).entries('h',('eagle',))
    assert HomeDiscoveryService(db).shelves(entries)['continuing'][0]['key']==entry.key
    assert client.get('/home/h/').status_code==200
    assert client.get('/home/h/').status_code==200
    assert HomePreferenceService(db).list('h')[0]['visit_count']==1
    with db.engine.connect() as conn:
        assert conn.execute(text('SELECT count(*) FROM catalog_items')).scalar()==before


def test_duplicate_save_name_can_be_corrected_without_overwriting(discovery_library):
    _,client,db,_=discovery_library
    client.set_cookie('flowinone_browse_mode','h');client.set_cookie('flowinone_browse_sources','eagle')
    entry=topic(db)
    original=SmartCollectionService(db).save(entry.label,'h','User choice',entry.rules)
    url='/library/collections/'+entry.key+'/home/'
    token=BeautifulSoup(client.get(url).data,'html.parser').select_one('input[name="csrf_token"]')['value']
    result=client.post(url,data={'csrf_token':token,'action':'save','save_label':entry.label})
    assert result.status_code==400
    assert BeautifulSoup(result.data,'html.parser').select_one('input[name="save_label"]')['value']==entry.label
    result=client.post(url,data={'csrf_token':token,'action':'save','save_label':'Different saved name'})
    assert result.status_code==303 and original.key not in result.location
    assert SmartCollectionService(db).get(original.key).description=='User choice'
