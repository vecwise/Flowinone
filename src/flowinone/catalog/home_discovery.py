"""Bounded Collection shelves, with exact counts from the shared query engine."""
from collections import Counter, OrderedDict
from datetime import datetime, timedelta, timezone
from functools import cached_property
from hashlib import sha256
import json
from threading import RLock
from weakref import WeakKeyDictionary

from sqlalchemy import text

from .browse import CatalogService
from .daily import today
from .collection_candidates import CollectionCandidateService, MIN_IMAGES, MIN_WORKS
from .collections import ALL_COLLECTIONS, all_collections
from . import home_cache
from .home_scope import browse_scope
from .query import CatalogQuery

_CACHE = WeakKeyDictionary()
_LOCK = RLock()
TYPE_OPTIONS = (('','全部主題'),('album','圖集合集'),('video','影片合集'),
                ('image','圖片主題'),('mixed','跨媒體主題'),('page','網頁／其他'))


def similar(left, right):
    union = left | right
    return bool(union) and len(left & right) / len(union) >= .8


def _current_statistics(stats, now):
    result = stats.copy()
    added_counts = result.pop('added_at_counts', None)
    if added_counts is not None:
        since = (now - timedelta(days=7)).isoformat()
        if since < result.pop('added_at_counts_since', ''):
            return None
        result['new_count'] = sum(count for added, count in added_counts.items() if added >= since)
    return result


class HomeDiscoveryService:
    def __init__(self, database):
        self.database = database
        self.catalog = CatalogService(database)
        self.candidates = CollectionCandidateService(database)
        self._member_dates = {}
        self._member_dates_context = None

    @cached_property
    def _statistics_build_days(self):
        return home_cache.recent_build_days(self.database, 'statistics')

    def _legacy_statistics(self, key, revision, day):
        days = (day,)
        if home_cache.is_publishing():
            days = dict.fromkeys((day, *self._statistics_build_days))
        for old_day in days:
            saved = home_cache.load(self.database, 'statistics', (key, revision, old_day))
            if saved is not None:
                return {**saved, 'members': frozenset(saved['members'])}
        return None

    def _upgrade_statistics(self, saved, revision, now):
        # The old snapshot already has the members. Only the recent date
        # range contributes to the rolling count, so read it once by index.
        since = (now - timedelta(days=7)).replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
        date_context = revision, since
        if date_context != self._member_dates_context:
            with self.database.engine.connect() as conn:
                dates = conn.execute(text('''
                    SELECT id,captured_at FROM catalog_items WHERE captured_at>=:since
                    UNION ALL
                    SELECT id,indexed_at FROM catalog_items WHERE captured_at IS NULL AND indexed_at>=:since
                '''), {'since': since})
                self._member_dates = dict(dates.all())
            self._member_dates_context = date_context
        counts = Counter(
            self._member_dates[item] for item in saved['members'] & self._member_dates.keys()
        )
        result = saved.copy()
        result.pop('new_count', None)
        return {**result, 'added_at_counts': dict(counts), 'added_at_counts_since': since}

    def statistics(self, collection, sources):
        query = CatalogQuery.create(mode=collection.mode, sources=sources,
            target='collection:' + collection.key, media=collection.default_media, presentation='works',
            archive=(collection.rules or {}).get('filters', {}).get('archive'))
        key, activity_revision = self.catalog._browse_cache_context(query)
        filters = (collection.rules or {}).get('filters', {})
        revision = activity_revision if filters.get('unviewed') or filters.get('favorite') else self.catalog.catalog_revision()
        now = datetime.now(timezone.utc)
        day = now.date().isoformat()
        relative_date = (collection.rules or {}).get('relative_days')
        context = (key, revision, day if relative_date else 'stable-membership')
        with _LOCK:
            cache = _CACHE.setdefault(self.database, OrderedDict())
            if context in cache:
                cache.move_to_end(context)
                current = _current_statistics(cache[context], now)
                if current is not None:
                    return current
        saved = home_cache.load(self.database, 'statistics', context)
        if saved is None and revision != activity_revision:
            saved = home_cache.load(self.database, 'statistics', (key, activity_revision, context[-1]))
            if saved is not None:
                home_cache.store(self.database, 'statistics', context, saved)
        if saved is not None:
            saved = {**saved, 'members': frozenset(saved['members'])}
            current = _current_statistics(saved, now)
            if current is not None:
                return current
            # A backwards clock change can move the seven-day cutoff outside
            # the saved date range; the saved membership still applies.
            legacy = saved
        else:
            legacy = self._legacy_statistics(key, activity_revision, day) if not relative_date else None
        if legacy is not None and saved is None and not home_cache.is_publishing():
            return legacy
        result = self._upgrade_statistics(legacy, revision, now) if legacy is not None else self._compute_statistics(
            collection, sources, query,
        )
        with _LOCK:
            cache[context] = result
            while len(cache) > 192:
                cache.popitem(last=False)
        if home_cache.is_publishing():
            home_cache.store(self.database, 'statistics', context, {**result, 'members': sorted(result['members'])})
        return _current_statistics(result, now)

    def _compute_statistics(self, collection, sources, query):
        if collection.rules is not None:
            from .smart_collections import SmartCollectionService
            members = SmartCollectionService(self.database).member_ids(collection,sources=sources,
                eagle_allowed=self.catalog._eagle_allowed(),archive=query.archive)
        elif collection in ALL_COLLECTIONS:
            members = None
        else:
            from dataclasses import replace
            sql, params = self.catalog.membership_query(replace(query,presentation=''))
            with self.database.engine.connect() as conn:
                members = set(conn.execute(text(sql),params).scalars())
        if (collection.rules or {}).get('relative_days'):
            # Date-bound collections turn over even when the rest of the
            # Catalog is cached. Project only their current members.
            scope, edges = browse_scope(self.database, collection.mode, sources, query.archive,
                                        candidate_ids=members)
        else:
            scope, edges = self._scope(collection.mode, sources, query.archive)
        # A built-in all-items Collection already has the projected scope.
        members = scope.keys() if members is None else members & scope.keys()
        # Fold only parents that satisfy this very Collection and source scope.
        folded = {member for album,member in edges if album in members and scope[album]['item_type']=='album'}
        rows = sorted((scope[item] for item in members-folded),key=lambda row:(row['added_at'] or '',row['id']),reverse=True)
        counts = Counter(row['category'] for row in rows)
        # Stable per Collection, but varied across shelves even when topics
        # overlap. A dominant medium naturally supplies most representatives.
        samples=[row['id'] for row in sorted((r for r in rows if r['thumbnail_ref']),
            key=lambda row:sha256((collection.key+row['id']).encode()).digest())[:3]]
        return {'count':len(rows), 'counts':dict(counts),
                  'members':frozenset(row['id'] for row in rows), 'sample_ids':samples[:3],
                  'content_kind':next(iter(counts)) if len(counts)==1 else 'mixed',
                  'updated_at':max((row['added_at'] or '' for row in rows), default=''),
                  'added_at_counts':dict(Counter(row['added_at'] for row in rows if row['added_at']))}

    def _scope(self, mode, sources, archive):
        return browse_scope(self.database,mode,sources,archive)

    def entries_context(self, mode, sources, discovery_limit):
        from .home_preferences import HomePreferenceService
        preferences = {row['entry_key']: row for row in HomePreferenceService(self.database).list(mode)}
        return (self.candidates.legacy_context(mode), sources, discovery_limit,
                (datetime.now(timezone.utc).date().isoformat(), today()), preferences)

    def prepare_entries(self, mode, sources, discovery_limit):
        with home_cache.build_lock(self.database, 'home', (mode,)), home_cache.on_demand():
            return self.entries(mode, sources, discovery_limit=discovery_limit)

    def entries(self, mode, sources, *, discovery_limit=None):
        if not sources:
            return []
        from .home_preferences import HomePreferenceService
        from .home_cache import load, store, is_publishing
        persistent_context = self.entries_context(mode, sources, discovery_limit)
        preferences = persistent_context[-1]
        saved_entries=load(self.database,'entries',persistent_context)
        if saved_entries is not None:
            return [{**entry,'members':frozenset(entry['members'])} for entry in saved_entries]
        saved=all_collections(self.database)
        preference_service = HomePreferenceService(self.database)
        saved_keys={c.key for c in saved}
        mapped={row['saved_collection_key']:row for row in preferences.values() if row['saved_collection_key'] in saved_keys}
        definitions = [(c.collection,c.kind,c.reason) for c in self.candidates.list(mode)
                       if preferences.get(c.collection.key,{}).get('saved_collection_key') not in saved_keys]
        live_keys={c.key for c,_,_ in definitions}
        for key,pref in preferences.items():
            if key not in live_keys and (pref['pinned'] or pref['last_visited_at']) and pref['rules_json'] and pref['saved_collection_key'] not in saved_keys:
                entry=preference_service.snapshot(key)
                definitions.append((entry,pref['candidate_kind'],entry.description))
        definitions.extend((c, 'saved' if c.key.startswith('custom-') else 'builtin', c.description)
                           for c in saved if c.mode == mode)
        if discovery_limit is not None:
            context=[d for d in definitions if d[1]=='context']
            automatic=[d for d in definitions if d[0].key.startswith('auto-') and d[1]!='context'
                       and not preferences.get(d[0].key,{}).get('hidden') and not preferences.get(d[0].key,{}).get('pinned')]
            required=[d for d in definitions if not d[0].key.startswith('auto-') or
                      preferences.get(d[0].key,{}).get('pinned') or preferences.get(d[0].key,{}).get('last_visited_at')]
            # Rotate before applying the bounded statistics budget. Otherwise
            # lower-volume topics never reach the daily draw.
            automatic.sort(key=lambda d: sha256(d[0].key.encode()).digest())
            if automatic:
                offset = today() * max(1, discovery_limit - len(context)) % len(automatic)
                automatic = automatic[offset:] + automatic[:offset]
            chosen=[*automatic[:max(0,discovery_limit-len(context))],*context,*required]
            definitions=list({d[0].key:d for d in chosen}.values())
        output = []
        from .aliases import AliasService
        aliases=AliasService(self.database).mapping()
        hidden_alias_rules={aliases.rule_key(json.loads(pref['rules_json'])) for pref in preferences.values()
            if pref['hidden'] and pref['rules_json']}
        for collection, kind, reason in definitions:
            pref=mapped.get(collection.key) or preferences.get(collection.key,{})
            if pref.get('hidden'):
                continue
            if collection.key.startswith('auto-') and aliases.rule_key(collection.rules) in hidden_alias_rules:
                continue
            stats = {**self.statistics(collection, sources)}
            if pref.get('cover_item_id') in stats['members']:
                stats['sample_ids']=[pref['cover_item_id']]+[item for item in stats['sample_ids'] if item!=pref['cover_item_id']][:2]
            if collection.key.startswith('auto-') and not (pref.get('pinned') or pref.get('last_visited_at')) and (stats['count'] < MIN_WORKS or
                (stats['content_kind']=='image' and stats['count'] < MIN_IMAGES)):
                continue
            output.append({'key':collection.key, 'label':collection.label, 'mode':mode, 'kind':kind,
                           'reason':reason, 'description':collection.description, 'rules':collection.rules,
                           'fallback':collection.cover, **stats,'pinned':bool(pref.get('pinned')),
                           'sort_order':pref.get('sort_order',0),'cover_item_id':pref.get('cover_item_id'),
                           'last_visited_at':pref.get('last_visited_at') or '',
                           'preference_key':pref.get('entry_key',collection.key)})
        if aliases.rows:
            kept={}
            for entry in sorted(output,key=lambda e:(not e['pinned'],not bool(e['last_visited_at']))):
                identity=('auto',aliases.rule_key(entry['rules'])) if entry['key'].startswith('auto-') else ('key',entry['key'])
                kept.setdefault(identity,entry)
            output=list(kept.values())
        if is_publishing():
            store(self.database,'entries',persistent_context,[{**entry,'members':sorted(entry['members'])} for entry in output])
        return output

    @staticmethod
    def shelves(entries, *, batch=0):
        # Stable within a day. Diversity is checked on real, scoped members.
        day = str(today())
        pinned=sorted((e for e in entries if e['pinned']),key=lambda e:(e['sort_order'],e['label'],e['key']))
        topics = [e for e in entries if not e['pinned'] and e['count'] and e['kind'] not in {'person','context'}
                  and not e['key'].endswith('-all')]
        topics.sort(key=lambda e: sha256((day+e['key']).encode()).digest())
        by_type = {key:[entry for entry in topics if entry['content_kind']==key]
                   for key in ('mixed','album','video','image','page')}
        balanced = []
        # Vary which media lead without giving large collections extra tickets.
        media = sorted(by_type, key=lambda kind: sha256((day+kind).encode()).digest())
        for index in range(len(topics)):
            for kind in media:
                values = by_type[kind]
                if index < len(values):
                    balanced.append(values[index])
        chosen, kinds = [], Counter()
        for entry in balanced:
            if kinds[entry['kind']]>=3 and entry['kind'] not in {'saved','builtin','topic','media'}:
                continue
            if not any(similar(entry['members'], other['members']) for other in [*pinned,*chosen]):
                chosen.append(entry)
                kinds[entry['kind']]+=1
        featured_slots=max(0,3-len(pinned))
        refresh_available=bool(featured_slots and len(chosen)>featured_slots)
        refresh_note=('精選皆為置頂集合，可先調整置頂。' if not featured_slots else
                      '目前可推薦的集合較少，暫時沒有其他精選可換。')
        if chosen:
            offset = (batch * max(1,featured_slots)) % len(chosen)
            chosen = chosen[offset:] + chosen[:offset]
        chosen=pinned+chosen
        people = sorted((e for e in entries if e['kind']=='person'),key=lambda e:sha256((day+e['key']).encode()).digest())[:6]
        recent = sorted((e for e in entries if e['new_count'] and not e['key'].endswith('-all')),
                        key=lambda e:(e['updated_at'],e['key']), reverse=True)
        recent_diverse = []
        for entry in recent:
            if not any(similar(entry['members'], other['members']) for other in recent_diverse):
                recent_diverse.append(entry)
            if len(recent_diverse)==4:
                break
        displayed = {e['key'] for e in chosen[:13]}
        saved = [e for e in entries if e['kind'] in {'saved','builtin'} and e['key'] not in displayed]
        continuing=sorted((e for e in entries if e['last_visited_at'] and e['count']),key=lambda e:e['last_visited_at'],reverse=True)[:4]
        return {'featured':chosen[:3], 'topics':chosen[3:13], 'people':people,
                'recent':recent_diverse, 'saved':saved,'continuing':continuing,
                'refresh_available':refresh_available,'refresh_note':refresh_note}

    def covers(self, entries, sources):
        """Resolve all displayed cover origins together, inside the same scope."""
        from .presentation import visible_items
        ids = list(dict.fromkeys(item for entry in entries for item in entry['sample_ids']))
        if not ids or not sources:
            return {}
        with self.database.engine.connect() as conn:
            items = [dict(row) for row in conn.execute(text(f'''
                SELECT i.id,i.item_type,i.media_category,i.title,i.description,i.thumbnail_ref
                FROM json_each(:ids) candidate
                CROSS JOIN catalog_items i ON i.id=candidate.value
                WHERE i.is_deleted=0 AND {self.catalog._visibility_sql()}
            '''), {'ids': json.dumps(ids)}).mappings()]
        items = visible_items(self.catalog, {'items':items}, CatalogQuery.create(sources=sources)) if sources else []
        provenance={}
        if ids:
            with self.database.engine.connect() as conn:
                for item,source,raw in conn.execute(text('''SELECT catalog_item_id,source_kind,metadata_json FROM catalog_origins
                    WHERE catalog_item_id IN (SELECT value FROM json_each(:ids))'''),{'ids':json.dumps(ids)}):
                    from .query import _json
                    provenance.setdefault(item,{})[source]=_json(raw,{}).get('thumbnail_ref')
        refs={}
        for item in items:
            origins=provenance.get(item['id'],{})
            selected=item.get('launch_source')
            origin_ref=origins.get(selected)
            # Legacy canonical thumbnails carry no origin provenance. Borrow
            # them only when the item has exactly one source kind.
            if ((origin_ref or set(origins)=={selected}) and item.get('thumbnail_ref')
                    and not item.get('thumbnail_is_fallback')):
                refs[item['id']]=item['thumbnail_ref']
        return {entry['key']:[{'id':item,'url':refs[item]} for item in entry['sample_ids'] if item in refs]
                for entry in entries}
