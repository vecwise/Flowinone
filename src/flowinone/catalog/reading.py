"""Continuation belongs to canonical works; every read revalidates live scope."""
from dataclasses import replace
import json
import time
from urllib.parse import parse_qs, parse_qsl, urlencode, urlsplit, urlunsplit

from sqlalchemy import text
from .albums import album_content_query, album_detail_link, album_page_path
from .browse import CatalogService
from .folders import local_root
from . import home_cache
from .query import CatalogQuery
from .query_params import query_pairs
from .targets import BrowseTarget, BrowseTargetService
from .video_durations import video_duration_label
from src.flowinone.ordering import natural_sort_key
from src.flowinone.identifiers import utc_now_text


def ordered_rows(catalog, query):
    """Use Catalog's exact membership and sort, without decorating every work."""
    query=replace(query,cursor='')
    joins,conditions,params,rank,_,prefix,eagle=catalog._selection_plan(query, browse_results=query.sort == 'daily')
    source=catalog._ordered_source(query,joins,conditions,params,prefix)
    profile=None
    if query.sort=='personalized':
        from .preferences import load_profile
        with catalog.database.engine.connect() as conn:
            profile=load_profile(conn,query.mode)
    order,direction,secondary,id_direction=catalog._ordering(query,rank,params,profile,eagle)
    extra=f',({secondary}) {direction}' if secondary else ''
    with catalog.database.engine.connect() as conn:
        return [dict(row) for row in conn.execute(text(f'''{prefix} SELECT i.id,i.title,({order}) sort_value
            FROM {source} {' '.join(joins)} WHERE {' AND '.join(conditions)}
            ORDER BY ({order}) {direction}{extra},i.id {id_direction}'''),params).mappings()]


class ReadingService:
    def __init__(self,database):
        self.database=database
        self.catalog=CatalogService(database)

    def visible(self,item_id,query):
        sql,params=self.catalog.membership_query(replace(query,cursor=''))
        with self.database.engine.connect() as conn:
            return bool(conn.execute(text(f'SELECT 1 FROM ({sql}) visible WHERE visible.id=:reading_id'),
                                     {**params,'reading_id':item_id}).scalar())

    def require(self,item_id,query):
        if not self.visible(item_id,query):
            raise LookupError('這筆作品不在目前模式與來源範圍。')
        return self.catalog.get(item_id)

    def for_origin(self, source, key, *, local_source=None):
        with self.database.engine.connect() as conn:
            rows = conn.execute(text("""
                SELECT catalog_item_id, detail_uri FROM catalog_origins WHERE source_kind=:source
                AND (source_key=:key OR source_path=:key) AND stale=0
                ORDER BY source_key=:key DESC, id
            """), {'source': source, 'key': key}).mappings()
            if source != 'local' or local_source is None:
                first = rows.first()
                return first['catalog_item_id'] if first else None
            root = local_root(local_source)
            same_root_id = None
            for row in rows:
                src = parse_qs(urlsplit(row['detail_uri'] or '').query).get('src', ['external'])[0]
                if src == local_source:
                    return row['catalog_item_id']
                if same_root_id is None and root is not None and local_root(src) == root:
                    same_root_id = row['catalog_item_id']
            return same_root_id

    def album_id(self,query):
        if not query.target.startswith('eagle_folder:') or 'eagle' not in query.sources:
            return None
        target=BrowseTarget.parse(query.target)
        if target.library!=BrowseTargetService(self.database).eagle_library():
            return None
        return BrowseTargetService(self.database).album_id(target)

    def album_query(self,item_id,query):
        if not self.visible(item_id, CatalogQuery.create(mode=query.mode, sources=query.sources)):
            raise LookupError('這筆作品不在目前模式與來源範圍。')
        origins=self.catalog.get_origins_for_items([item_id]).get(item_id,{})
        metadata=(origins.get('eagle') or {}).get('metadata') or {}
        if metadata.get('source_object')!='folder':
            raise ValueError('這筆作品沒有可閱讀的圖集。')
        return album_content_query(
            metadata['library_signature'], metadata['folder_id'],
            sources=query.sources, mode=query.mode, item_type='image',
        )

    def album_pages(self, reading):
        context = self.catalog._navigator_cache_context(reading)
        pages = home_cache.load(self.database, 'navigator:album_order', context)
        if pages is not None:
            return pages
        with home_cache.build_lock(self.database, 'album', context), home_cache.on_demand():
            pages = home_cache.load(self.database, 'navigator:album_order', context)
            if pages is None:
                pages = ordered_rows(self.catalog, reading)
                home_cache.store(self.database, 'navigator:album_order', context, pages)
        return pages

    def get(self,item_id):
        with self.database.engine.connect() as conn:
            row=conn.execute(text('SELECT * FROM catalog_reading_progress WHERE item_id=:id'),{'id':item_id}).mappings().first()
        return dict(row) if row else None

    def save(self,item_id,query,*,position=0,duration=0,member_id='',completed=None,context=None,observed_at=None):
        base=CatalogQuery.create(mode=query.mode,sources=query.sources)
        item=self.require(item_id,base)
        if item['item_type'] not in {'album','video'}:
            raise ValueError('目前只保存圖集與影片進度。')
        if item['item_type']=='album':
            pages=self.album_pages(self.album_query(item_id,query))
            ids=[p['id'] for p in pages]
            if member_id not in ids:
                raise ValueError('這一頁已不在目前可閱讀的圖集範圍。')
            position,duration=ids.index(member_id)+1,len(ids)
        elif not self.visible(item_id,query):
            raise LookupError('這部影片不在目前的瀏覽條件中。')
        elif duration and position>duration:
            raise ValueError('影片進度不能超過片長。')
        if context and context.mode!=query.mode:
            raise ValueError('返回集合的模式不相符。')
        now=int(time.time()*1000)
        observed=observed_at if observed_at is not None else now
        if abs(observed-now)>300000:
            raise ValueError('進度時間已過期，請重新整理後再試。')
        previous=self.get(item_id) or {}
        done=bool(completed if completed is not None else previous.get('completed',False))
        values={'id':item_id,'kind':item['item_type'],'member':member_id or None,'position':position,
            'duration':duration,'completed':int(done),'context':json.dumps((context or query).public_dict()),
            'observed':observed,'now':utc_now_text()}
        with self.database.write_transaction() as conn:
            conn.execute(text('''INSERT INTO catalog_reading_progress VALUES
                (:id,:kind,:member,:position,:duration,:completed,:context,:observed,:now)
                ON CONFLICT(item_id) DO UPDATE SET member_id=excluded.member_id,position=excluded.position,
                duration=excluded.duration,completed=excluded.completed,context_json=excluded.context_json,
                observed_at=excluded.observed_at,updated_at=excluded.updated_at
                WHERE excluded.observed_at>=catalog_reading_progress.observed_at'''),values)
            if item['item_type'] == 'video' and duration > 0:
                from .video_durations import save_durations
                save_durations(self.database, conn, [{
                    'id': item_id, 'fingerprint': item['content_fingerprint'], 'duration': duration,
                }])
        return self.get(item_id)

    def resume_url(self,item_id,query,*,return_to=None,member_id=None):
        item=self.require(item_id,CatalogQuery.create(sources=query.sources))
        query=replace(query,mode=item['browse_mode'])
        if member_id is None:
            member_id=(self.get(item_id) or {}).get('member_id')
        elif item['item_type']!='album':
            return None
        if item['item_type']!='album' or not member_id:
            from .presentation import visible_items
            decorated=visible_items(self.catalog,{'items':[item]},query)
            if not decorated:
                return None
            if decorated[0].get('album_detail_uri'):
                return album_detail_link(decorated[0], query, return_to=return_to)
            return decorated[0]['reader_uri']
        reading=self.album_query(item_id,query)
        pages=self.album_pages(reading)
        ids=[p['id'] for p in pages]
        if member_id not in ids:
            return None
        index=ids.index(member_id)
        start=(index//reading.limit)*reading.limit
        if start:
            before=pages[start-1]
            reading=replace(reading,cursor=self.catalog._encode_cursor(reading,before['sort_value'],before['id']))
        pairs=query_pairs(reading,cursor=reading.cursor,return_to=return_to)+[('resume_page',member_id)]
        return album_page_path(item_id)+'?'+urlencode(pairs)+'#item-'+member_id

    def next_album(self,item_id,context,*,return_to=None):
        if not context.target.startswith('collection:') or context.target.startswith('collection:series-'):
            return None
        books=ordered_rows(self.catalog,replace(context,media='album',item_type='',presentation='works',cursor=''))
        ids=[b['id'] for b in books]
        following=ids[ids.index(item_id)+1:] if item_id in ids else [i for i in ids if i!=item_id]
        with self.database.engine.connect() as conn:
            completed=set(conn.execute(text('SELECT item_id FROM catalog_reading_progress WHERE completed=1')).scalars())
        following=[i for i in following if i not in completed]
        if not following:
            return None
        item=self.catalog.get(following[0])
        from .presentation import visible_items
        cards=visible_items(self.catalog,{'items':[item]},context)
        if not cards:
            return None
        card=cards[0]
        destination=urlsplit(card.get('album_detail_uri') or card['launch_uri'])
        pairs=[(key,value) for key,value in parse_qsl(destination.query) if key!='return_to']
        pairs.append(('return_to', return_to or '/navigator/?'+urlencode(query_pairs(context,cursor=context.cursor))))
        card['reader_uri']=card['launch_uri']=urlunsplit(destination._replace(query=urlencode(pairs)))
        return card

    def decorate(self,items):
        if not items:
            return
        with self.database.engine.connect() as conn:
            rows={row['item_id']:dict(row) for row in conn.execute(text('''SELECT * FROM catalog_reading_progress
                WHERE item_id IN (SELECT value FROM json_each(:ids))'''),{'ids':json.dumps([i['id'] for i in items])}).mappings()}
        for item in items:
            if item['id'] in rows:
                row=rows[item['id']]
                item['reading_progress']=row
                item['reading_label']=('已讀完' if row['kind']=='album' else '已看完') if row['completed'] else (
                    f"續看第 {int(row['position'])} 頁" if row['kind']=='album' else f"續看 {int(row['position'])//60}:{int(row['position'])%60:02d}")
                if row['kind'] == 'video' and row['duration'] > 0 and (row['completed'] or row['position'] > 0):
                    position = min(row['position'], row['duration'])
                    item['video_progress_label'] = '已看完' if row['completed'] else f'看到 {video_duration_label(position)}'
