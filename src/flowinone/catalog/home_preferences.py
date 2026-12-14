"""Collection presentation choices; never modify source files or memberships."""
import json

from sqlalchemy import text

from .collections import Collection, get_collection
from .modes import normalize_mode
from .smart_collections import SmartCollectionService
from src.flowinone.resource_library.models import utc_now_text


class HomePreferenceService:
    def __init__(self,database):
        self.database=database

    def list(self,mode):
        with self.database.engine.connect() as conn:
            rows=conn.execute(text('''SELECT p.*,s.label saved_label FROM collection_home_preferences p
                LEFT JOIN smart_collections s ON s.id=p.saved_collection_key WHERE p.mode=:mode
                ORDER BY p.sort_order,COALESCE(s.label,p.label),p.entry_key'''),{'mode':normalize_mode(mode)}).mappings()
            return [{**dict(row),'label':row['saved_label'] or row['label']} for row in rows]

    def snapshot(self,key):
        with self.database.engine.connect() as conn:
            row=conn.execute(text('SELECT * FROM collection_home_preferences WHERE entry_key=:key'),{'key':key}).mappings().first()
        if not row or not row['rules_json']:
            raise LookupError('找不到這個 Collection。')
        rules=SmartCollectionService.validate_rules(json.loads(row['rules_json']))
        mode=normalize_mode(row['mode'])
        return Collection(key,row['label'],mode,row['description'],(),'',
                          'collection_'+('non_h' if mode=='non-h' else mode)+'.svg',rules)

    def _row(self,collection,conn):
        row=conn.execute(text('SELECT * FROM collection_home_preferences WHERE entry_key=:key OR saved_collection_key=:key'),
                         {'key':collection.key}).mappings().first()
        if row:
            return dict(row)
        rules=json.dumps(collection.rules,ensure_ascii=False) if collection.key.startswith('auto-') else ''
        kind='saved'
        if rules:
            filters=collection.rules['filters']
            attributes=filters.get('attribute',[])
            kind=('person' if any(value.startswith('people=') for value in attributes) else
                  'region' if any(value.startswith('country=') for value in attributes) else
                  'folder' if collection.rules['folders'] else 'media' if filters.get('media') else
                  'context' if collection.rules.get('relative_days') or filters.get('unviewed') or filters.get('favorite') else 'topic')
        row={'entry_key':collection.key,'mode':collection.mode,'label':collection.label,'description':collection.description,
             'rules_json':rules,'candidate_kind':kind,'updated_at':utc_now_text()}
        conn.execute(text('''INSERT OR IGNORE INTO collection_home_preferences(entry_key,mode,label,description,rules_json,candidate_kind,updated_at)
            VALUES(:entry_key,:mode,:label,:description,:rules_json,:candidate_kind,:updated_at)'''),row)
        return row

    def update(self,key,action,*,sources,cover_item_id='',order=0,pinned=False,hidden=False):
        if action not in {'pin','unpin','hide','restore','settings','reset_cover'}:
            raise ValueError('不支援這個集合整理操作。')
        collection=get_collection(key,self.database)
        if action=='settings':
            try:
                order=int(order)
            except (TypeError,ValueError):
                raise ValueError('置頂順序需要整數。') from None
            if not 0<=order<=9999:
                raise ValueError('置頂順序需介於 0 至 9999。')
            if cover_item_id:
                from .home_discovery import HomeDiscoveryService
                existing=next((row for row in self.list(collection.mode) if row['entry_key']==key or row['saved_collection_key']==key),{})
                retains_existing=cover_item_id==existing.get('cover_item_id')
                if not retains_existing and (not sources or cover_item_id not in HomeDiscoveryService(self.database).statistics(collection,sources)['members']):
                    raise ValueError('封面作品已不在目前集合與來源範圍內，請重新選擇。')
        values={'pin':{'pinned':1},'unpin':{'pinned':0},'hide':{'hidden':1},'restore':{'hidden':0},
                'reset_cover':{'cover_item_id':None},
                'settings':{'pinned':int(pinned),'hidden':int(hidden),'sort_order':order,'cover_item_id':cover_item_id or None}}[action]
        with self.database.write_transaction() as conn:
            row=self._row(collection,conn)
            # Column names come only from the fixed action map above.
            assignments=','.join(name+'=:'+name for name in values)
            conn.execute(text('UPDATE collection_home_preferences SET '+assignments+',updated_at=:now WHERE entry_key=:key'),
                         {**values,'now':utc_now_text(),'key':row['entry_key']})
        return collection

    def save_candidate(self,key,*,label=None):
        if not key.startswith('auto-'):
            raise ValueError('只有自動主題需要存成智慧集合。')
        collection=get_collection(key,self.database)
        smart=SmartCollectionService(self.database)
        with self.database.engine.connect() as conn:
            saved=conn.execute(text('SELECT saved_collection_key FROM collection_home_preferences WHERE entry_key=:key'),{'key':key}).scalar()
        if saved:
            return smart.get(saved)
        # Preserve an existing manually edited Collection; never overwrite it.
        entry=smart.save(collection.label if label is None else label,collection.mode,collection.description,collection.rules)
        with self.database.write_transaction() as conn:
            row=self._row(collection,conn)
            conn.execute(text('UPDATE collection_home_preferences SET saved_collection_key=:saved,updated_at=:now WHERE entry_key=:key'),
                         {'saved':entry.key,'now':utc_now_text(),'key':row['entry_key']})
        return entry

    def visit(self,collection):
        with self.database.write_transaction() as conn:
            row=self._row(collection,conn)
            conn.execute(text('UPDATE collection_home_preferences SET last_visited_at=:now,visit_count=visit_count+1 WHERE entry_key=:key'),
                         {'now':utc_now_text(),'key':row['entry_key']})
