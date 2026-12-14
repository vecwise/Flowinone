"""Real Catalog ownership, durable decisions, and the shared management form."""
import json

from bs4 import BeautifulSoup
import pytest
from sqlalchemy import text
from werkzeug.datastructures import MultiDict

from run import create_app
from src.flowinone.catalog.browse import CatalogService
from src.flowinone.catalog.media import media_classification_sql
from src.flowinone.catalog.media_review import MediaReviewChanged, MediaReviewService
from src.flowinone.catalog.query import CatalogQuery
from src.flowinone.catalog.sync import CatalogSyncService
from src.flowinone.catalog.workbench import library_counts
from src.flowinone.resource_library.database import ResourceDatabase, get_resource_database


@pytest.fixture
def library(tmp_path, monkeypatch):
    monkeypatch.setattr(CatalogService, '_eagle_allowed', lambda self: True)
    monkeypatch.setattr('src.flowinone.catalog.blueprint.is_eagle_available', lambda: True)
    monkeypatch.setattr('src.flowinone.web.common.compute_feature_flags', lambda: {})
    path=tmp_path/'review.db'
    app=create_app({'TESTING':True,'FLOWINONE_RESOURCE_DB_PATH':str(path),
        'FLOWINONE_CATALOG_SYNC_INLINE':False,'FLOWINONE_RESOURCE_LINK_THUMBNAILS':False})
    db=get_resource_database(path)
    items=[]
    with db.write_transaction() as conn:
        for index in range(28):
            url='https://example.test/content/'+str(index)
            title=f'收藏 {index:02d} <script>test</script>'
            item_id=CatalogSyncService(db)._upsert(conn, identity_key=f'review-{index}',source_kind='bookmarks',
                source_key=str(index),item_type='web_page',title=title,original_url=url,detail_uri=url,
                tags=(('shared','manual'),),metadata={'folder_path':'Bookmarks Bar / Review'})
            items.append(dict(id=item_id,title=title,original_url=url,reason='播放器與圖片混合；尚不能確定主體。'))
    service=MediaReviewService(db)
    service.import_items(items)
    return app,db,service,items


def row(db,item_id):
    with db.engine.connect() as conn:
        return dict(conn.execute(text('SELECT * FROM catalog_media_reviews WHERE catalog_item_id=:id'),{'id':item_id}).mappings().one())


def save(service,db,item_id,decision):
    return service.save(item_id,decision,row(db,item_id)['revision'])


def form(client, item_id, query=''):
    response=client.get('/library/media-review/'+query)
    assert response.status_code==200
    soup=BeautifulSoup(response.data,'html.parser')
    item=soup.select_one('[data-media-review-item="'+item_id+'"]')
    target=soup.select_one('#media-review-decisions')
    assert item is not None and target is not None
    # Exercise the supported single-item protocol from a form open before deployment.
    return target,{'csrf_token':target.select_one('[name=csrf_token]')['value'],
                   'item_id':item_id,'revision':item.select_one('[name="revision_'+item_id+'"]')['value']}


def page_form(client,query=''):
    page=BeautifulSoup(client.get('/library/media-review/'+query).data,'html.parser')
    target=page.select_one('#media-review-decisions')
    data=MultiDict((node['name'],node.get('value','')) for node in target.select('input[name]'))
    for select in target.select('select[name]'):
        selected=select.select_one('option[selected]')
        data[select['name']]=selected['value'] if selected else ''
    return target,data


@pytest.mark.parametrize('decision',['video','album','page'])
def test_save_is_durable_shared_by_cards_filters_counts_and_pagination(library,decision):
    _app,db,service,items=library
    item_id=items[0]['id']; catalog=CatalogService(db)
    query=CatalogQuery.create(media=decision,limit=1)
    old=catalog.list(query)['total_estimate']
    save(service,db,item_id,decision)
    assert catalog.get(item_id)['media_category']==decision
    assert catalog.get(item_id)['item_type']=='web_page'
    assert catalog.list(query)['total_estimate']==old+(0 if decision=='page' else 1)
    if decision!='page':
        assert catalog.list(query)['items'][0]['id']==item_id
        channel=CatalogQuery.create(channel=decision,q='收藏 00')
        result=catalog.list(channel)
        assert {i['id'] for i in result['items']}=={item_id}
        assert result['items'][0]['media_category']==decision
        assert result['facets']['sources']==dict(bookmarks=1)
        assert library_counts(db,('bookmarks',),media=decision)['all']==1
        assert not catalog.matching_ids(CatalogQuery.create(channel='album' if decision=='video' else 'video'),[item_id])
    other=ResourceDatabase(db.path,migrate=False)
    try:
        assert CatalogService(other).get(item_id)['media_category']==decision
    finally:
        other.engine.dispose()
    with db.engine.connect() as conn:
        assert conn.execute(text(f'SELECT i.media_category, {media_classification_sql()} FROM catalog_items i WHERE id=:id'),
                            {'id':item_id}).one()==(decision,decision)
    assert service.page()['counts']==dict(total=28,pending=27,saved=1)
    original=items[0]
    with db.engine.connect() as conn:
        stored=conn.execute(text('SELECT title,item_type,original_url FROM catalog_items WHERE id=:id'),{'id':item_id}).one()
    assert stored==(original['title'],'web_page',original['original_url'])


def test_keep_page_overrides_future_url_rules_and_resync_keeps_manual_decision(library,monkeypatch):
    _,db,service,items=library
    item=items[0]
    save(service,db,item['id'],'video')
    save(service,db,item['id'],'page')
    monkeypatch.setattr('src.flowinone.catalog.media.local_media_url_rules',lambda: {'video':(('example.test','/content/%'),)})
    with db.write_transaction() as conn:
        CatalogSyncService(db)._upsert(conn,identity_key='review-0',source_kind='bookmarks',source_key='0',
            item_type='web_page',title=item['title'],original_url=item['original_url'],detail_uri=item['original_url'],metadata={})
    assert CatalogService(db).get(item['id'])['media_category']=='page'
    assert CatalogService(db).get(items[1]['id'])['media_category']=='video'
    assert not CatalogService(db).matching_ids(CatalogQuery.create(channel='video'),[item['id']])
    assert service.import_items(items)==dict(added=0,refreshed=0,unchanged=28)
    assert row(db,item['id'])['decision']=='page'


def test_indexed_channel_reads_do_not_evaluate_the_url_policy(library, monkeypatch):
    _,db,review,items=library
    item_id=items[0]['id']
    save(review,db,item_id,'album')

    def unexpected_rules():
        pytest.fail('Indexed reads must use the persisted media category')

    monkeypatch.setattr('src.flowinone.catalog.media.local_media_url_rules',unexpected_rules)
    catalog=CatalogService(db)
    query=CatalogQuery.create(channel='album',sources=['bookmarks'])
    result=catalog.list(query)
    assert result['total_estimate']==1
    assert result['items'][0]['id']==item_id and result['items'][0]['media_category']=='album'
    assert catalog.get(item_id)['media_category']=='album'
    assert library_counts(db,query.sources,media='album')['all']==1


def test_upgrade_backfills_existing_manual_decisions(tmp_path):
    import sqlite3
    from alembic import command
    from src.flowinone.resource_library.database import _alembic_config

    path = tmp_path / 'before-media-category.sqlite3'
    command.upgrade(_alembic_config(path), '0031_confirmed_series')
    url = 'https://example.test/book/123'
    with sqlite3.connect(path) as conn:
        conn.execute("""INSERT INTO catalog_items(id,identity_key,item_type,title,original_url,indexed_at)
            VALUES('existing','existing','bookmark','Existing bookmark',?,'2026-11-21')""", (url,))
        conn.execute("""INSERT INTO catalog_media_reviews VALUES
            ('existing','R001',?,'Manual review','album','review-revision','2026-11-21','2026-11-21')""", (url,))

    db = get_resource_database(path)
    try:
        with db.engine.connect() as conn:
            assert conn.exec_driver_sql("""SELECT item_type,original_url,media_category
                FROM catalog_items WHERE id='existing'""").one() == ('bookmark',url,'album')
        assert row(db,'existing')['revision'] == 'review-revision'
    finally:
        db.dispose()


def test_concurrent_save_url_drift_and_native_type_change_fail_closed(library):
    _,db,service,items=library
    item=items[0]; original=row(db,item['id'])
    save(service,db,item['id'],'album')
    with pytest.raises(MediaReviewChanged):
        service.save(item['id'],'video',original['revision'])
    assert row(db,item['id'])['decision']=='album'
    with db.write_transaction() as conn:
        conn.execute(text('UPDATE catalog_items SET original_url=:url WHERE id=:id'),{'id':item['id'],'url':'https://example.test/changed'})
    assert CatalogService(db).get(item['id'])['media_category']=='page'
    with pytest.raises(MediaReviewChanged): save(service,db,item['id'],'video')
    with db.write_transaction() as conn:
        conn.execute(text('UPDATE catalog_items SET original_url=:url,item_type=\'image\' WHERE id=:id'),{'id':item['id'],'url':item['original_url']})
    assert CatalogService(db).get(item['id'])['media_category']=='image'
    with pytest.raises(MediaReviewChanged): save(service,db,item['id'],'album')


def test_import_is_atomic_and_rejects_mismatched_missing_and_native_items(library):
    _,db,service,items=library
    for bad in ({**items[0],'id':'missing'},{**items[0],'original_url':'https://elsewhere.test/'},
                {**items[0],'title':'Changed title'}):
        with pytest.raises(ValueError): service.import_items([items[1],bad])
    with db.engine.connect() as conn:
        assert conn.execute(text('SELECT COUNT(*) FROM catalog_media_reviews')).scalar_one()==28
    with db.write_transaction() as conn:
        conn.execute(text('DELETE FROM catalog_media_reviews'))
    with pytest.raises(ValueError): service.import_items([items[1],{**items[0],'id':'missing'}])
    assert service.page()['counts']['total']==0
    with db.write_transaction() as conn:
        conn.execute(text("UPDATE catalog_items SET item_type='image' WHERE id=:id"),{'id':items[0]['id']})
    with pytest.raises(ValueError): service.import_items([items[0]])


@pytest.mark.parametrize('count',[1,3])
def test_decision_and_cache_revision_roll_back_together_on_failure(library,monkeypatch,count):
    _,db,service,items=library
    def fail(*args,**kwargs): raise RuntimeError('invalidation failed')
    monkeypatch.setattr(CatalogService,'mark_browse_data_changed',fail)
    original={item['id']:row(db,item['id']) for item in items[:count]}
    with pytest.raises(RuntimeError):
        if count==1: save(service,db,items[0]['id'],'video')
        else: service.save_many([dict(id=item['id'],decision='video',revision=original[item['id']]['revision']) for item in items[:count]])
    assert {item['id']:row(db,item['id']) for item in items[:count]}==original


def test_importing_another_batch_preserves_existing_reference_numbers(library):
    _,db,service,items=library
    original={item['id']:row(db,item['id'])['review_key'] for item in items}
    with db.write_transaction() as conn:
        item_id=CatalogSyncService(db)._upsert(conn,identity_key='new-batch',source_kind='bookmarks',source_key='new-batch',
            item_type='web_page',title='Another saved page',original_url='https://another.example/entry',
            detail_uri='https://another.example/entry',metadata={})
    service.import_items([dict(id=item_id,title='Another saved page',original_url='https://another.example/entry',reason='Needs review')])
    assert row(db,item_id)['review_key']=='R029'
    assert {item['id']:row(db,item['id'])['review_key'] for item in items}==original


def test_other_process_cache_refreshes_after_saved_decision(library):
    _,db,service,items=library
    other=ResourceDatabase(db.path,migrate=False)
    try:
        catalog=CatalogService(other); query=CatalogQuery.create(channel='album')
        assert catalog.list(query)['total_estimate']==0
        save(service,db,items[0]['id'],'album')
        result=catalog.list(query)
        assert result['total_estimate']==1
        assert result['items'][0]['media_category']=='album'
    finally:
        other.engine.dispose()


@pytest.mark.parametrize('url',['javascript:alert(1)','https://user:password@example.test/item','/internal-only'])
def test_page_does_not_expose_unsafe_original_links(library,url):
    app,db,service,items=library; item=items[0]
    with db.write_transaction() as conn:
        conn.execute(text('UPDATE catalog_items SET original_url=:url WHERE id=:id'),{'url':url,'id':item['id']})
    response=app.test_client().get('/library/media-review/')
    page=BeautifulSoup(response.data,'html.parser')
    assert not page.select_one('[data-media-review-item="'+item['id']+'"] .media-review-original')


@pytest.mark.parametrize('ui',['baseline','workbench'])
def test_page_reuses_management_shows_links_reasons_and_persists_each_choice(library,ui):
    app,db,service,items=library; client=app.test_client(); item=items[0]
    target,data=form(client,item['id'],'?ui='+ui)
    page=BeautifulSoup(client.get('/library/media-review/?ui='+ui).data,'html.parser')
    assert page.select_one('a.app-settings[aria-current=page]')['aria-label'] == '設定與管理'
    assert page.select_one('.mode-tabs [aria-current=page]').text=='媒體待確認'
    assert int(page.select_one('.mode-tabs [aria-current=page]')['data-count']) == service.page()['counts']['pending']
    assert not page.select('main img,main video')
    assert '<script>test</script>' in page.select_one('[data-media-review-item="'+item['id']+'"]').text
    link=page.select_one('[data-media-review-item="'+item['id']+'"] .media-review-original')
    assert link['href']==item['original_url'] and link['target']=='_blank'
    assert set(link['rel'])=={'noopener','noreferrer'}
    assert set(o['value'] for o in target.select('select option'))=={'','video','album','page'}
    response=client.post(target['action'],data={**data,'decision':'video'})
    assert response.status_code==303
    assert 'ui='+ui in response.location
    assert row(db,item['id'])['decision']=='video'
    saved=BeautifulSoup(client.get('/library/media-review/?status=saved&q=收藏%2000').data,'html.parser')
    assert len(saved.select('[data-media-review-item]'))==1
    assert '已儲存：影片' in saved.text
    target,data=form(client,item['id'],'?status=saved&q=收藏%2000')
    assert client.post(target['action'],data={**data,'decision':'album'}).status_code==303
    assert CatalogService(db).get(item['id'])['media_category']=='album'


def test_security_validation_conflicts_and_cookies_do_not_hide_management_candidates(library):
    app,db,service,items=library; client=app.test_client(); item=items[0]
    client.set_cookie('flowinone_browse_mode','music')
    target,data=form(client,item['id'])
    assert client.post(target['action'],data={'item_id':item['id'],'decision':'video'}).status_code==403
    assert client.post(target['action'],data={**data,'decision':'video'},headers={'Origin':'https://attacker.example'}).status_code==403
    assert client.post(target['action'],data={**data,'decision':'image'}).status_code==400
    assert client.post(target['action'],data=MultiDict([*data.items(),('decision','video'),('decision','album')])).status_code==400
    save(service,db,item['id'],'page')
    assert client.post(target['action'],data={**data,'decision':'video'}).status_code==409
    assert row(db,item['id'])['decision']=='page'
    assert client.get('/library/media-review/?status=invalid').status_code==400
    assert client.get('/library/media-review/?page=-1').status_code==400


def test_search_paging_empty_state_and_reimport_cli(library,tmp_path):
    app,db,service,items=library
    assert len(service.page()['items'])==25
    assert len(service.page(page=2)['items'])==3
    assert service.page(q='not-present')['items']==[]
    assert service.page(q='收藏 00')['items'][0]['catalog_item_id']==items[0]['id']
    path=tmp_path/'review.json'; path.write_text(json.dumps(items,ensure_ascii=False))
    result=app.test_cli_runner().invoke(args=['catalog-media-review-import',str(path)])
    assert result.exit_code==0,result.output
    assert "'unchanged': 28" in result.output
    client=app.test_client()
    empty=BeautifulSoup(client.get('/library/media-review/?q=not-present').data,'html.parser')
    assert '找不到符合條件' in empty.text
    assert not empty.select('[data-media-review-item]')


@pytest.mark.parametrize('ui',['baseline','workbench'])
def test_save_page_only_commits_selected_rows_and_keeps_query_context(library,ui):
    app,db,service,items=library; client=app.test_client()
    target,data=page_form(client,'?ui='+ui+'&q=收藏&status=pending&page=1')
    ids=data.getlist('review_item_id')
    original={item_id:row(db,item_id) for item_id in ids}
    for item_id,decision in zip(ids,('video','album','page')):
        data['decision_'+item_id]=decision
    data['action']='save_page'
    response=client.post(target['action'],data=data)
    assert response.status_code==303
    assert 'ui='+ui in response.location and 'status=pending' in response.location and 'page=1' in response.location
    for item_id,decision in zip(ids,('video','album','page')):
        assert row(db,item_id)['decision']==decision
        assert CatalogService(db).get(item_id)['media_category']==decision
    for item_id in ids[3:]: assert row(db,item_id)==original[item_id]
    assert service.page()['counts']==dict(total=28,pending=25,saved=3)
    assert '已儲存本頁 3 筆選擇' in client.get(response.location).text
    assert all(row(db,item['id'])['decision'] is None for item in items if item['id'] not in ids)


def test_empty_batch_and_cleared_saved_choice_do_not_change_anything(library):
    app,db,service,items=library; client=app.test_client()
    target,data=page_form(client)
    original={item['id']:row(db,item['id']) for item in items}
    data['action']='save_page'
    response=client.post(target['action'],data=data)
    assert response.status_code==303
    assert '本頁尚未選擇分類，沒有變更' in client.get(response.location).text
    assert {item['id']:row(db,item['id']) for item in items}==original
    save(service,db,items[0]['id'],'album')
    target,data=page_form(client,'?status=saved')
    data['decision_'+items[0]['id']]=''
    data['action']='save_page'
    before=row(db,items[0]['id'])
    assert client.post(target['action'],data=data).status_code==303
    assert row(db,items[0]['id'])==before


def test_full_page_batch_updates_filters_and_leaves_the_next_page_untouched(library):
    app,db,service,items=library; client=app.test_client()
    catalog=CatalogService(db)
    assert catalog.list(CatalogQuery.create(channel='album'))['total_estimate']==0
    target,data=page_form(client)
    ids=data.getlist('review_item_id')
    assert len(ids)==25
    untouched={item['id']:row(db,item['id']) for item in items if item['id'] not in ids}
    for item_id in ids: data['decision_'+item_id]='album'
    data['action']='save_page'
    response=client.post(target['action'],data=data)
    assert response.status_code==303
    assert service.page()['counts']==dict(total=28,pending=3,saved=25)
    assert catalog.list(CatalogQuery.create(channel='album'))['total_estimate']==25
    assert all(row(db,item_id)==original for item_id,original in untouched.items())


@pytest.mark.parametrize('failure',['conflict','url_changed','removed','invalid_decision'])
def test_batch_failure_rolls_back_all_rows_and_preserves_choices(library,failure):
    app,db,service,items=library; client=app.test_client()
    target,data=page_form(client,'?status=all')
    first,last=data.getlist('review_item_id')[:2]
    data['decision_'+first]='video'
    data['decision_'+last]='album'
    data['action']='save_page'
    if failure=='conflict': save(service,db,last,'page')
    elif failure in ('url_changed','removed'):
        with db.write_transaction() as conn:
            if failure=='url_changed': conn.execute(text('UPDATE catalog_items SET original_url=:url WHERE id=:id'),{'url':'https://example.test/new','id':last})
            else: conn.execute(text('UPDATE catalog_items SET is_deleted=1 WHERE id=:id'),{'id':last})
    else: data['decision_'+last]='image'
    before_first,before_last=row(db,first),row(db,last)
    response=client.post(target['action'],data=data)
    assert response.status_code==(400 if failure=='invalid_decision' else 409)
    assert row(db,first)==before_first and row(db,last)==before_last
    page=BeautifulSoup(response.data,'html.parser')
    assert page.select_one('[role=alert]')
    assert page.select_one('[name="decision_'+first+'"] option[selected]')['value']=='video'
    if failure=='conflict':
        assert page.select_one('[name="decision_'+last+'"] option[selected]')['value']=='album'
        assert '已儲存：維持網頁' in page.select_one('[data-media-review-item="'+last+'"]').text


def test_unselected_stale_row_is_ignored_and_single_button_still_saves_only_one(library):
    app,db,service,items=library; client=app.test_client()
    target,data=page_form(client)
    first,second,unselected=data.getlist('review_item_id')[:3]
    data['decision_'+first]='video'
    data['decision_'+second]='album'
    data['save_item']=first
    assert client.post(target['action'],data=data).status_code==303
    assert row(db,first)['decision']=='video' and row(db,second)['decision'] is None
    target,data=page_form(client)
    ids=data.getlist('review_item_id'); selected,stale=ids[:2]
    save(service,db,stale,'page')
    data['decision_'+selected]='album'; data['action']='save_page'
    assert client.post(target['action'],data=data).status_code==303
    assert row(db,selected)['decision']=='album' and row(db,stale)['decision']=='page'


def test_batch_rejects_duplicate_or_excessive_rows_and_uses_existing_csrf(library):
    app,db,service,items=library; client=app.test_client()
    target,data=page_form(client); first=data.getlist('review_item_id')[0]
    data['decision_'+first]='video'; data['action']='save_page'
    without_token=data.copy(); without_token.pop('csrf_token')
    assert client.post(target['action'],data=without_token).status_code==403
    assert client.post(target['action'],data=data,headers={'Origin':'https://attacker.example'}).status_code==403
    duplicate=data.copy(); duplicate.add('review_item_id',first)
    assert client.post(target['action'],data=duplicate).status_code==400
    duplicate=data.copy(); duplicate.add('decision_'+first,'album')
    assert client.post(target['action'],data=duplicate).status_code==400
    duplicate=data.copy(); duplicate.add('action','invalid')
    assert client.post(target['action'],data=duplicate).status_code==400
    selections=[dict(id=item['id'],decision='video',revision=row(db,item['id'])['revision']) for item in items]
    with pytest.raises(ValueError,match='25'): service.save_many(selections)
    with pytest.raises(ValueError,match='重複'): service.save_many([selections[0],selections[0]])
    assert service.page()['counts']['saved']==0


@pytest.mark.parametrize('batch',[False,True])
def test_success_receipts_only_acknowledge_saved_draft_edits(library,batch):
    app,db,service,items=library; client=app.test_client()
    target,data=page_form(client)
    first,second,blank=data.getlist('review_item_id')[:3]
    data['decision_'+first]='video'; data['draft_token_'+first]='edit-first'
    data['decision_'+second]='album'; data['draft_token_'+second]='edit-second'
    data['draft_token_'+blank]='edit-cleared'
    data['action' if batch else 'save_item']='save_page' if batch else first
    response=client.post(target['action'],data=data)
    assert response.status_code==303
    page=BeautifulSoup(client.get(response.location).data,'html.parser')
    receipts=json.loads(page.select_one('[data-media-review-saved]').text)
    expected=[dict(id=first,choice='video',token='edit-first')]
    if batch: expected.append(dict(id=second,choice='album',token='edit-second'))
    assert receipts==[dict(scope=service.draft_scope,items=expected)]
    assert row(db,second)['decision']==('album' if batch else None)
    assert row(db,blank)['decision'] is None


def test_failed_save_preserves_draft_tokens_and_never_acknowledges_them(library):
    app,db,service,items=library; client=app.test_client()
    target,data=page_form(client,'?status=all')
    first,second=data.getlist('review_item_id')[:2]
    data['decision_'+first]='video'; data['draft_token_'+first]='first-token'
    data['decision_'+second]='album'; data['draft_token_'+second]='second-token'
    data['action']='save_page'; save(service,db,second,'page')
    response=client.post(target['action'],data=data)
    assert response.status_code==409
    page=BeautifulSoup(response.data,'html.parser')
    assert json.loads(page.select_one('[data-media-review-saved]').text)==[]
    assert page.select_one('[data-media-review-scope]')['data-media-review-submitted']=='1'
    for item_id,token in ((first,'first-token'),(second,'second-token')):
        assert page.select_one('[name="draft_token_'+item_id+'"]')['value']==token
    assert row(db,first)['decision'] is None


def test_last_pending_item_has_receipt_without_a_form_and_scopes_do_not_reveal_paths(library):
    app,db,service,items=library; client=app.test_client()
    item=items[0]
    target,data=page_form(client,'?q=收藏%2000')
    data['decision_'+item['id']]='video'; data['draft_token_'+item['id']]='last-token'; data['action']='save_page'
    response=client.post(target['action'],data=data)
    page=BeautifulSoup(client.get(response.location).data,'html.parser')
    assert page.select_one('#media-review-decisions') is None
    assert page.select_one('script[src$="js/media_review.js"]')
    assert json.loads(page.select_one('[data-media-review-saved]').text)[0]['items'][0]['token']=='last-token'
    assert len(service.draft_scope)==20 and str(db.path) not in page.text
    other=ResourceDatabase(db.path.parent/'other.db')
    try: assert MediaReviewService(other).draft_scope!=service.draft_scope
    finally: other.engine.dispose()


def test_full_page_receipt_fits_cookie_and_invalid_tokens_cannot_commit(library):
    app,db,service,items=library; client=app.test_client()
    target,data=page_form(client)
    first=data.getlist('review_item_id')[0]
    data['decision_'+first]='video'; data['draft_token_'+first]='x'*65; data['action']='save_page'
    assert client.post(target['action'],data=data).status_code==400
    assert service.page()['counts']['saved']==0
    data['draft_token_'+first]='edit-first'; data.add('draft_token_'+first,'duplicate')
    assert client.post(target['action'],data=data).status_code==400
    target,data=page_form(client)
    for index,item_id in enumerate(data.getlist('review_item_id')):
        data['decision_'+item_id]='album'; data['draft_token_'+item_id]=f'edit-{index:02d}-'+item_id
    data['action']='save_page'
    response=client.post(target['action'],data=data)
    assert response.status_code==303
    assert all(len(cookie)<4093 for cookie in response.headers.getlist('Set-Cookie'))
    page=BeautifulSoup(client.get(response.location).data,'html.parser')
    assert len(json.loads(page.select_one('[data-media-review-saved]').text)[0]['items'])==25
