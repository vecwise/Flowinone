"""Explicit aliases unify live queries and topics, without changing source text."""
import json
from dataclasses import replace
import pytest
from bs4 import BeautifulSoup
from sqlalchemy import text
from test_home_discovery_engine import discovery_library
from src.flowinone.catalog.aliases import AliasService
from src.flowinone.catalog.browse import CatalogService
from src.flowinone.catalog.classification import ClassificationService
from src.flowinone.catalog.query import CatalogQuery
from src.flowinone.catalog.home_discovery import HomeDiscoveryService
from src.flowinone.catalog.home_preferences import HomePreferenceService


def ids_for(db,**values):
    service=CatalogService(db)
    query=CatalogQuery.create(mode='h',sources=['eagle'],presentation='works',**values)
    sql,params=service.membership_query(query)
    with db.engine.connect() as conn:
        return set(conn.execute(text(sql),params).scalars())


def test_tag_aliases_merge_filters_topics_search_and_restore(discovery_library):
    app,client,db,ids=discovery_library
    service=AliasService(db)
    before=ids_for(db,tags=['nature'])|ids_for(db,tags=['studio'])
    with db.engine.connect() as conn:
        raw=list(conn.execute(text('SELECT * FROM catalog_item_tags ORDER BY catalog_item_id,tag_id,source')))
    preview=service.preview('tag','studio','nature',CatalogQuery.create(mode='h',sources=['eagle']))
    assert preview['combined_count']==len(before)
    assert not service.mapping().rows
    service.save('tag','studio','nature')
    assert ids_for(db,tags=['nature'])==ids_for(db,tags=['studio'])==before
    assert ids_for(db,tags=['studio','nature'],tag_mode='all')==before
    assert ids_for(db,q='studio')==ids_for(db,q='nature')==before
    facets=CatalogService(db).facets(CatalogQuery.create(mode='h',sources=['eagle']))
    assert 'studio' not in facets['tags']
    entries=HomeDiscoveryService(db).entries('h',('eagle',))
    assert len([e for e in entries if e['kind']=='topic' and e['label']=='nature'])==1
    with db.engine.connect() as conn:
        assert list(conn.execute(text('SELECT * FROM catalog_item_tags ORDER BY catalog_item_id,tag_id,source')))==raw
    service.delete('tag','studio')
    assert ids_for(db,tags=['nature'])!=ids_for(db,tags=['studio'])


def test_named_person_targets_follow_explicit_aliases_without_merging_anonymous_people(discovery_library):
    app,_,db,ids=discovery_library
    from src.flowinone.catalog.artifacts import PersonService
    people=PersonService(db)
    old,new,anonymous=people.create('Stage name'),people.create('Official'),people.create()
    people.link(old['id'],ids['eagle-4']);people.link(new['id'],ids['eagle-5']);people.link(anonymous['id'],ids['local-0'])
    AliasService(db).save('people','Stage name','Official')
    preview=AliasService(db).preview('people','Stage name','Official',CatalogQuery.create(mode='h',sources=['eagle']))
    assert preview['combined_count']==2
    assert ids_for(db,target='person:'+old['id'])==ids_for(db,target='person:'+new['id'])=={ids['eagle-4'],ids['eagle-5']}
    assert ids_for(db,q='Official')=={ids['eagle-4'],ids['eagle-5']}
    assert not ids_for(db,target='person:'+anonymous['id'])


@pytest.mark.parametrize('field',['author','artist'])
def test_creator_alias_preview_and_search_use_effective_fields(discovery_library,field):
    _,_,db,ids=discovery_library
    classification=ClassificationService(db)
    classification.save_field(field,field,'multi',[])
    classification.update(ids['eagle-4'],{field:['Pen Name']})
    classification.update(ids['eagle-5'],{field:['Official Name']})
    classification.update(ids['local-4'],{field:['Pen Name']})
    alias=AliasService(db)
    query=CatalogQuery.create(mode='h',sources=['eagle'])
    assert alias.preview('people','Pen Name','Official Name',query)['combined_count']==2
    alias.save('people','Pen Name','Official Name')
    expected={ids['eagle-4'],ids['eagle-5']}
    assert ids_for(db,q='Pen Name')==ids_for(db,q='Official Name')==expected
    assert ids_for(db,attribute=[field+'=Official Name'])==expected
    classification.update(ids['eagle-4'],{field:[]})
    assert ids_for(db,q='Official Name')=={ids['eagle-5']}
    assert alias.preview('people','Pen Name','Official Name',query)['combined_count']==1
    assert alias.preview('people','Pen Name','Official Name',replace(query,mode='music'))['combined_count']==0


def test_person_alias_respects_manual_empty_and_keeps_raw_values(discovery_library):
    _,_,db,ids=discovery_library
    AliasService(db).save('people','Artist A','Painter')
    expected={ids[f'eagle-{i}'] for i in range(3)}
    assert ids_for(db,attribute=['people=Painter'])==expected
    assert ids_for(db,attribute=['people=Artist A'])==expected
    assert ids_for(db,q='Painter')==expected
    item=CatalogService(db).get(ids['eagle-0'])
    assert item['classification']['fields']['people']['values']==['Painter']
    assert item['classification']['fields']['people']['raw_values']==['Artist A']
    with db.engine.connect() as conn:
        assert conn.execute(text("SELECT values_json FROM catalog_field_values WHERE catalog_item_id=:id AND field_key='people' AND source='user'"),{'id':ids['eagle-0']}).scalar()=='["Artist A"]'
    ClassificationService(db).update(ids['eagle-0'],{'people':[]})
    assert ids['eagle-0'] not in ids_for(db,attribute=['people=Painter'])
    assert ids_for(db,attribute=['people=Painter'])==ids_for(db,attribute=['people=Artist A'])


def test_alias_graph_rejects_ambiguity_chains_and_cycles(discovery_library):
    _,_,db,_=discovery_library
    service=AliasService(db)
    service.save('people','Old name','Official')
    for kind,alias,canonical in [('people','Old name','Another'),('people','Official','Old name'),
                                 ('people','Third','Old name'),('tag','','nature'),('bad','a','b')]:
        with pytest.raises(ValueError):service.save(kind,alias,canonical)
    service.save('people','OLD NAME','Official')  # Idempotent, normalized lookup.
    assert len(service.mapping().rows)==1


def test_existing_pins_and_hidden_rules_follow_alias_equivalence(discovery_library):
    _,_,db,_=discovery_library
    home=HomeDiscoveryService(db)
    old=next(c.collection for c in home.candidates.list('h') if c.collection.rules.get('tags')==['studio'])
    prefs=HomePreferenceService(db);prefs.update(old.key,'pin',sources=('eagle',))
    AliasService(db).save('tag','studio','nature')
    entries=home.entries('h',('eagle',))
    assert next(e for e in entries if e['key']==old.key)['pinned']
    rule=AliasService(db).mapping().rule_key(old.rules)
    assert len([e for e in entries if e['key'].startswith('auto-') and AliasService(db).mapping().rule_key(e['rules'])==rule])==1
    prefs.update(old.key,'hide',sources=('eagle',))
    assert not [e for e in home.entries('h',('eagle',)) if e['key'].startswith('auto-') and AliasService(db).mapping().rule_key(e['rules'])==rule]


def test_alias_forms_preview_are_read_only_errors_preserve_input(discovery_library):
    _,client,db,_=discovery_library
    client.set_cookie('flowinone_browse_sources','eagle');client.set_cookie('flowinone_browse_mode','h')
    page=BeautifulSoup(client.get('/library/classification/').data,'html.parser')
    token=page.select_one('[data-alias-form] [name=csrf_token]')['value']
    data={'action':'alias_preview','alias_kind':'tag','alias_name':'studio','canonical_name':'nature','csrf_token':token}
    response=client.post('/library/classification/',data=data)
    assert response.status_code==200 and '合併後' in response.get_data(as_text=True)
    assert AliasService(db).mapping().rows==[]
    assert client.post('/library/classification/',data={**data,'action':'alias_save'},follow_redirects=True).status_code==200
    bad=client.post('/library/classification/',data={**data,'action':'alias_save','canonical_name':'Other'})
    assert bad.status_code==400 and 'Other' in bad.get_data(as_text=True)
    assert client.post('/library/classification/',data={**data,'action':'alias_delete'},follow_redirects=True).status_code==200
    assert not AliasService(db).mapping().rows
