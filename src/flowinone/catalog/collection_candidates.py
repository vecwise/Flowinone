"""Stable, explainable topic rules derived from visible Catalog metadata."""
from collections import defaultdict
from dataclasses import dataclass
from hashlib import sha256
import json
import re
from threading import RLock
from weakref import WeakKeyDictionary

from sqlalchemy import text

from .browse import CatalogService
from .classification import own_fields, describe_many
from .collections import Collection
from .mode_compat import HASH_MODES
from .modes import normalize_mode
from .home_modes import HOME_MODES
from .query import CatalogQuery, _json
from .smart_collections import empty_rules
from .targets import BrowseTargetService

_CACHE = WeakKeyDictionary()
_LOCK = RLock()
MIN_WORKS = 3
MIN_IMAGES = 12
MAX_CANDIDATES = 80
_NOISE = {'h','non-h','general','music','成人','adult','nsfw','18+','有碼','無碼','有码','无码','uncensored',
          'censored','image','images','video','videos','jpg','jpeg','png','webp','gif','mp4','webm',
          '圖片','影片','圖集','收藏','全部','大量雜未整理','已上傳kurogi備份'}


def meaningful(label):
    value = str(label).strip()
    return (1 < len(value) <= 80 and value.casefold() not in _NOISE
            and not re.search(r'^(?:(?:site|source|sync|status|parser|import|file|media)[:-]|https?://|\d+$)|:\d+$', value, re.I))


@dataclass(frozen=True)
class Candidate:
    collection: Collection
    kind: str
    reason: str
    seed_ids: frozenset


def candidate(mode, label, kind, reason, rules, ids):
    rules = {**empty_rules(), **rules}
    digest = sha256(json.dumps([HASH_MODES.get(mode, mode), rules], sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:24]
    cover = 'collection_' + mode + '.svg'
    entry = Collection('auto-' + mode + '-' + digest, label[:80], mode, reason, (), '', cover, rules)
    return Candidate(entry, kind, reason, frozenset(ids))


class CollectionCandidateService:
    def __init__(self, database):
        self.database = database
        self.catalog = CatalogService(database)

    def context(self, mode):
        key, revision = self.catalog._navigator_cache_context(CatalogQuery.create(mode=mode))
        return (key, revision, BrowseTargetService(self.database).eagle_library())

    def legacy_context(self, mode):
        key, revision = self.catalog._browse_cache_context(CatalogQuery.create(mode=mode))
        return (key, revision, BrowseTargetService(self.database).eagle_library())

    def list(self, mode):
        from dataclasses import asdict
        from .home_cache import load, store, is_publishing

        mode = normalize_mode(mode)
        context = self.context(mode)
        with _LOCK:
            cached = _CACHE.setdefault(self.database, {})
            if context not in cached:
                saved = load(self.database, 'candidates', context)
                needs_publish = saved is None
                if needs_publish:
                    saved = load(self.database, 'candidates', self.legacy_context(mode))
                values = (tuple(Candidate(Collection(**{**row['collection'],'terms':tuple(row['collection']['terms'])}),
                    row['kind'],row['reason'],frozenset(row['seed_ids'])) for row in saved)
                    if saved is not None else self._build(mode))
                if len(cached) >= 6:
                    cached.clear()
                cached[context] = values, needs_publish
            values, needs_publish = cached[context]
            if needs_publish and is_publishing():
                store(self.database,'candidates',context,[{'collection':asdict(c.collection),'kind':c.kind,
                    'reason':c.reason,'seed_ids':sorted(c.seed_ids)} for c in values])
                cached[context] = values, False
            return values

    def get(self, key):
        match = re.fullmatch(r'auto-(general|nsfw|music)-[0-9a-f]{24}', key)
        if not match:
            raise LookupError('這個主題目前無法使用。')
        entry = next((c.collection for c in self.list(match[1]) if c.collection.key == key), None)
        if entry is None:
            raise LookupError('這個主題已沒有足夠的可用內容，請返回首頁調整來源或主題。')
        return entry

    def _build(self, mode):
        from .home_scope import browse_scope
        scope,edges=browse_scope(self.database,mode)
        folded={member for album,member in edges if album in scope and scope[album]['item_type']=='album'}
        work_ids=scope.keys()-folded
        groups, names = defaultdict(set), {}
        with self.database.engine.connect() as conn:
            from .aliases import AliasMap
            aliases=AliasMap(conn)
            if not work_ids:
                return ()
            media_ids = defaultdict(set)
            for item_id in work_ids:
                media_ids[scope[item_id]['item_type']].add(item_id)
            ordered_ids = sorted(work_ids)
            work = {'work_ids': json.dumps(ordered_ids)}
            # Read source and user tags; album member unions are not new facts.
            for row in conn.execute(text('''SELECT it.catalog_item_id,t.normalized_name
                FROM json_each(:work_ids) work
                CROSS JOIN catalog_item_tags it ON it.catalog_item_id=work.value
                JOIN catalog_tags t ON t.id=it.tag_id WHERE it.source!='eagle_folder_member' '''), work):
                if meaningful(row[1]):
                    groups[('tag', aliases.canonical('tag',row[1]))].add(row[0])
            fields = own_fields(conn, ordered_ids)
            # Unfolded members can inherit confirmed metadata from a parent
            # outside this browse scope. Reuse the existing resolver, in batches.
            inherited_ids = sorted(work_ids.intersection(member for _, member in edges))
            for start in range(0,len(inherited_ids),400):
                resolved = describe_many(conn,inherited_ids[start:start+400])
                fields.update({item:info['fields'] for item,info in resolved.items()})
            for item_id, item_fields in fields.items():
                for key, field in item_fields.items():
                    if key not in HOME_MODES[mode]['fields'] or field['conflict']:
                        continue
                    for label in field['values']:
                        if meaningful(label):
                            groups[(key, label)].add(item_id)
            raw = conn.execute(text("SELECT metadata_json FROM runtime_state WHERE component='eagle_mode_folders'")).scalar()
            snapshot = _json(raw, {})
            library = BrowseTargetService(self.database).eagle_library()
            folders = snapshot.get('folders', {}) if snapshot.get('library') == library else {}
            for row in conn.execute(text('''SELECT o.catalog_item_id,o.metadata_json
                FROM json_each(:work_ids) work
                CROSS JOIN catalog_origins o ON o.catalog_item_id=work.value
                WHERE o.source_kind='eagle' AND o.stale=0'''), work):
                meta = _json(row[1], {})
                ids = [meta['folder_id']] if meta.get('source_object') == 'folder' and meta.get('library_signature') == library else meta.get('folders', [])
                for value in ids:
                    folder_id = value if isinstance(value,str) else value.get('id') or value.get('folderId') or value.get('folder_id')
                    seen = set()
                    while folder_id in folders and folder_id not in seen:
                        seen.add(folder_id)
                        label = folders[folder_id].get('name', '')
                        if meaningful(label):
                            names[folder_id] = label
                            groups[('folder', folder_id)].add(row[0])
                        folder_id = folders[folder_id].get('parent_id')
        output = []
        kinds = {'tag':'topic','topics':'topic','country':'region','people':'person','folder':'folder',
                 'studio':'studio','series':'series','author':'person','artist':'person','genre':'topic'}
        budgets = defaultdict(int)
        for (field, value), ids in sorted(groups.items(), key=lambda pair:(-len(pair[1]),pair[0])):
            if len(ids) < MIN_WORKS or budgets[field] >= (24 if field in {'tag','topics'} else 16):
                continue
            rules = empty_rules()
            if field == 'tag':
                rules['tags'] = [value]
            elif field == 'folder':
                rules['folders'] = [f'eagle_tree:{library}:{value}']
            else:
                rules['filters'] = {'attribute':[field + '=' + value]}
            label = names[value] if field == 'folder' else value
            reason = {'tag':'依收藏標籤','topics':'依已確認題材','people':'依已確認人物',
                      'country':'依作品地區','folder':'來自 Eagle 主題階層','series':'依系列資料',
                      'studio':'依工作室資料','author':'依已確認作者',
                      'artist':'依已確認音樂創作者','genre':'依已確認音樂類型'}[field]
            output.append(candidate(mode, label, kinds[field], reason, rules, ids))
            budgets[field] += 1
        for media, suffix, minimum in [('album','圖集',MIN_WORKS),('image','圖片',MIN_IMAGES)]:
            focused = [(key,ids & media_ids[media]) for key,ids in groups.items() if key[0] in {'tag','topics'}]
            for (field,value),ids in sorted(focused,key=lambda pair:(-len(pair[1]),pair[0]))[:12]:
                if len(ids)<minimum:
                    continue
                rules = empty_rules()
                rules['filters'] = {'media':media}
                if field=='tag':
                    rules['tags']=[value]
                else:
                    rules['filters']['attribute']=['topics='+value]
                output.append(candidate(mode,value+' · '+suffix,'media','依主題組成的'+suffix+'合集',rules,ids))
        # Bounded combinations provide another path without a Cartesian product.
        topics = [c for c in output if c.kind == 'topic'][:8]
        people = [c for c in output if c.kind == 'person'][:8]
        for person in people:
            for topic in topics[:3]:
                shared = person.seed_ids & topic.seed_ids
                if len(shared) >= MIN_WORKS and shared != person.seed_ids and shared != topic.seed_ids:
                    rules = {**topic.collection.rules, 'match':'all', 'filters':person.collection.rules['filters']}
                    output.append(candidate(mode, person.collection.label + ' · ' + topic.collection.label,
                                            'topic', '人物與題材的交集', rules, shared))
                    break
        # Reserve space across dimensions; high-frequency tags must not crowd
        # out people, folders, regions, or the useful context collections.
        by_kind = defaultdict(list)
        for entry in output:
            by_kind[entry.kind].append(entry)
        output = []
        for index in range(24):
            for kind in ('topic','media','person','folder','region','studio','series'):
                if index < len(by_kind[kind]) and len(output) < MAX_CANDIDATES - 3:
                    output.append(by_kind[kind][index])
        # Context collections remain useful when descriptive metadata is sparse.
        for label, rules, reason in [
            ('最近加入', {'relative_days':30}, '最近 30 天加入的作品'),
            ('尚未瀏覽', {'filters':{'unviewed':True}}, '還沒開啟過的收藏'),
            ('我的最愛', {'filters':{'favorite':True}}, '你已標記最愛的作品')]:
            if len(work_ids) >= MIN_WORKS:
                output.append(candidate(mode, label, 'context', reason, rules, ()))
        return tuple(output[:MAX_CANDIDATES])
