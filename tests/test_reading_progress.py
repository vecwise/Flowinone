"""Progress survives sessions and respects the same live work/source membership."""
import json
import time
from dataclasses import replace
from urllib.parse import urlencode,urlsplit,parse_qs
from bs4 import BeautifulSoup
import pytest
from sqlalchemy import text
from test_eagle_albums import albums
from src.flowinone.catalog.reading import ReadingService,ordered_rows
from src.flowinone.catalog.query import CatalogQuery
from src.flowinone.catalog.browse import CatalogService
from src.flowinone.resource_library.database import ResourceDatabase


def book_data(albums):
    app,client,db,*_=albums
    reading=ReadingService(db)
    query=CatalogQuery.create(mode='general',sources=['eagle'],target='collection:general-all',sort='title')
    with db.engine.connect() as conn:
        book=conn.execute(text("SELECT catalog_item_id FROM catalog_origins WHERE source_key LIKE :key AND stale=0"),{'key':'folder:%:work'}).scalar()
    pages=ordered_rows(reading.catalog,reading.album_query(book,query))
    return app,client,db,reading,query,book,pages


def test_album_resume_lands_in_later_batch_and_returns_to_collection(albums):
    app,client,db,reading,query,book,pages=book_data(albums)
    reading.save(book,query,member_id=pages[79]['id'],context=query)
    other=ReadingService(ResourceDatabase(db.path,migrate=False))
    assert other.get(book)['position']==80
    response=client.get(f'/catalog/items/{book}/resume/')
    target=urlsplit(response.location)
    args=parse_qs(target.query)
    assert args['sort']==['page_order'] and args['resume_page']==[pages[79]['id']]
    assert args['cursor'] and 'view' not in args
    assert parse_qs(urlsplit(args['return_to'][0]).query)['target']==['collection:general-all']
    page=BeautifulSoup(client.get(response.location).data,'html.parser')
    assert page.select_one(f'[data-navigator-item="{pages[79]["id"]}"]')
    assert page.select_one('[data-album-reader]')
    focus = client.get(f'/catalog/items/{book}/resume/', query_string={'focus_thumbnail': pages[48]['id']})
    assert urlsplit(focus.location).fragment == f'item-{pages[48]["id"]}'
    assert parse_qs(urlsplit(focus.location).query)['focus_thumbnail'] == ['1']
    assert other.get(book)['position'] == 80
    assert client.get(f'/catalog/items/{book}/resume/?focus_thumbnail=unrelated').status_code == 404
    other.database.engine.dispose()


def test_next_album_never_leaves_collection_or_repeats_completed(albums):
    _,_,db,reading,query,_,_=book_data(albums)
    books=ordered_rows(reading.catalog,replace(query,media='album',presentation='works'))
    assert len(books)==2
    first,last=books[0]['id'],books[1]['id']
    next_book=reading.next_album(first,query)
    assert next_book['id']==last
    back=parse_qs(urlsplit(next_book['launch_uri']).query)['return_to'][0]
    assert parse_qs(urlsplit(back).query)['target']==['collection:general-all']
    pages=ordered_rows(reading.catalog,reading.album_query(last,query))
    reading.save(last,query,member_id=pages[0]['id'],completed=True)
    assert reading.next_album(first,query) is None
    assert reading.next_album(first,replace(query,sources=('local',))) is None


def test_progress_resume_and_next_preserve_collection_batch_cursor(albums):
    _,client,db,reading,query,book,pages=book_data(albums)
    query=replace(query,limit=1)
    cursor=reading.catalog.list(query,include_facets=False)['next_cursor']
    assert cursor
    context=replace(query,cursor=cursor)
    response=client.post(f'/api/catalog/items/{book}/progress',json={
        'member_id':pages[79]['id'],'query':query.public_dict(),'context':context.public_dict()})
    assert response.status_code==200
    assert json.loads(reading.get(book)['context_json'])['cursor']==cursor
    for suffix in ('','?'+urlencode({'return_to':'/navigator/?'+urlencode({'target':query.target,'cursor':cursor,'source':'eagle'})})):
        destination=client.get(f'/catalog/items/{book}/resume/'+suffix).location
        back=parse_qs(urlsplit(destination).query)['return_to'][0]
        assert parse_qs(urlsplit(back).query)['cursor']==[cursor]
    first=ordered_rows(reading.catalog,replace(query,media='album',presentation='works'))[0]['id']
    following=reading.next_album(first,context)
    assert following
    back=parse_qs(urlsplit(following['launch_uri']).query)['return_to'][0]
    assert parse_qs(urlsplit(back).query)['cursor']==[cursor]


def test_progress_rejects_hidden_wrong_source_and_unrelated_pages(albums):
    _,client,db,reading,query,book,pages=book_data(albums)
    with pytest.raises(LookupError):
        reading.save(book,replace(query,sources=('local',)),member_id=pages[0]['id'])
    with pytest.raises(ValueError):
        reading.save(book,query,member_id='unrelated')
    reading.catalog.record_event(book,'hide')
    with pytest.raises(LookupError):
        reading.resume_url(book,query)


def test_video_api_validates_time_and_rejects_stale_writes(albums):
    _,client,db,reading,query,_,_=book_data(albums)
    with db.engine.connect() as conn:
        video=conn.execute(text("SELECT catalog_item_id FROM catalog_origins WHERE source_key='video'")).scalar()
    endpoint=f'/api/catalog/items/{video}/progress'
    now=int(time.time()*1000)
    data={'position':30,'duration':60,'query':query.public_dict(),'observed_at':now}
    assert client.post(endpoint,json=data).status_code==200
    assert client.post(endpoint,json={**data,'position':10,'observed_at':now-10}).status_code==200
    assert reading.get(video)['position']==30
    for position in (-1,61,float('nan')):
        assert client.post(endpoint,json={**data,'position':position}).status_code==400
    assert client.post(endpoint,json=data,headers={'Origin':'https://elsewhere.test'}).status_code==403
    assert client.post(endpoint,json={**data,'query': {**data['query'], 'sources': ['local']}}).status_code==404


def test_home_continuation_is_live_and_does_not_change_content_revision(albums):
    _,client,db,reading,query,book,pages=book_data(albums)
    before=reading.catalog._browse_cache_context(query)
    reading.save(book,query,member_id=pages[9]['id'],context=query)
    assert reading.catalog._browse_cache_context(query)==before
    page=BeautifulSoup(client.get('/home/general/?source=eagle').data,'html.parser')
    assert '續看第 10 頁' in page.select_one('#home-reading').find_parent('section').text
    assert '續看第 10 頁' not in client.get('/home/general/?source=local').get_data(as_text=True)


def test_album_reader_uses_its_own_pages_across_modes(albums):
    _, client, _, _, _, book, pages = book_data(albums)
    path = f'/albums/{book}/'
    for mode in ('nsfw', 'music', 'unknown'):
        result = client.get(path, query_string={'source': 'eagle', 'mode': mode})
        assert result.status_code == 200, mode
        assert BeautifulSoup(result.data, 'html.parser').select_one(f'[data-navigator-item="{pages[0]["id"]}"]')
    assert client.get(path + '?source=local').status_code == 404
