"""Durable smart rules compiled through the existing Catalog query engine."""
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
import json
import re
from threading import RLock
from weakref import WeakKeyDictionary

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from src.flowinone.identifiers import new_id, utc_now_text
from .collections import Collection
from .modes import normalize_mode
from .query import CatalogQuery, CATALOG_SOURCES, CATALOG_FILTER_KEYS, _normalize_tag
from .search import search_terms

SEARCH_KEYS = {'q', 'tags', 'tag_mode'}
FILTER_KEYS = CATALOG_FILTER_KEYS - SEARCH_KEYS
_MEMBERSHIPS = WeakKeyDictionary()
_MEMBERSHIP_LOCK = RLock()


def empty_rules():
    return {'keywords': [], 'tags': [], 'tag_mode': 'any', 'folders': [], 'match': 'any', 'filters': {}}


def _strings(values, limit, length):
    if not isinstance(values, list) or len(values) > limit:
        raise ValueError(f'條件最多 {limit} 筆。')
    if any(not isinstance(value, str) or len(value) > length for value in values):
        raise ValueError(f'條件每筆最多 {length} 字。')
    return list(dict.fromkeys(value.strip() for value in values if value.strip()))


class SmartCollectionService:
    def __init__(self, database):
        self.database = database

    @staticmethod
    def validate_rules(rules):
        from .targets import BrowseTarget
        if not isinstance(rules, dict) or not set(empty_rules()) <= set(rules) or set(rules) - set(empty_rules()) - {'relative_days'}:
            raise ValueError('集合條件格式不正確。')
        if 'relative_days' in rules and (type(rules['relative_days']) is not int or not 1 <= rules['relative_days'] <= 36500):
            raise ValueError('相對日期需為 1 至 36500 天。')
        keywords = _strings(rules['keywords'], 12, 300)
        if any(not search_terms(value) for value in keywords):
            raise ValueError('請輸入可搜尋的文字，並填完整欄位條件。')
        tags = list(dict.fromkeys(_normalize_tag(value) for value in _strings(rules['tags'], 40, 160)))
        folders = _strings(rules['folders'], 30, 1000)
        for value in folders:
            if value.startswith('bookmarks_folder:'):
                path = value.partition(':')[2]
                if not path or len(path) > 500 or any(ord(c) < 32 for c in path):
                    raise ValueError('書籤資料夾格式不正確。')
            elif BrowseTarget.parse(value).kind not in {'local_folder', 'eagle_tree', 'eagle_folder'}:
                raise ValueError('請選擇本機、Eagle 或書籤資料夾。')
        if rules['tag_mode'] not in {'any', 'all'} or rules['match'] not in {'any', 'all'}:
            raise ValueError('請選擇任一或全部條件符合。')
        filters = rules['filters']
        if not isinstance(filters, dict) or set(filters) - FILTER_KEYS:
            raise ValueError('不支援這組搜尋篩選；Collection 不能巢狀引用其他集合。')
        if filters.get('target') and BrowseTarget.parse(filters['target']).kind == 'collection':
            raise ValueError('不支援巢狀 Collection。請從收藏搜尋設定條件。')
        query = CatalogQuery.create(strict_filters=True, **filters)
        normalized = query.filter_dict(exclude=SEARCH_KEYS)
        if not (keywords or tags or folders or query.has_filters() or rules.get('relative_days')):
            raise ValueError('至少填一個搜尋條件、標籤、資料夾或其他篩選。')
        return {**rules, 'keywords': keywords, 'tags': tags, 'folders': folders, 'filters': normalized}

    @staticmethod
    def _entry(row):
        mode = row['mode']
        return Collection(key=row['id'], label=row['label'], mode=mode, description=row['description'],
                          terms=(), default_media='', cover='collection_' + mode + '.svg',
                          rules=json.loads(row['rules_json']))

    def list(self):
        with self.database.engine.connect() as conn:
            return [self._entry(row) for row in conn.execute(text(
                'SELECT * FROM smart_collections ORDER BY created_at,id')).mappings()]

    def get(self, key):
        with self.database.engine.connect() as conn:
            row = conn.execute(text('SELECT * FROM smart_collections WHERE id=:id'), {'id': key}).mappings().first()
        if row is None:
            raise LookupError('找不到這個 Collection。')
        return self._entry(row)

    def save(self, label, mode, description, rules, *, key=None):
        from .browse import CatalogService
        label, description = str(label).strip(), str(description).strip()
        if not label or len(label) > 80 or len(description) > 400:
            raise ValueError('名稱必填、最多 80 字；說明最多 400 字。')
        mode, rules = normalize_mode(mode), self.validate_rules(rules)
        if key:
            self.get(key)
        identifier, now = key or 'custom-' + new_id(), utc_now_text()
        try:
            with self.database.write_transaction() as conn:
                if key:
                    conn.execute(text('''UPDATE smart_collections SET label=:label,mode=:mode,description=:description,
                        rules_json=:rules,updated_at=:now WHERE id=:id'''),
                        {'id': identifier, 'label': label, 'mode': mode, 'description': description, 'rules': json.dumps(rules, ensure_ascii=False), 'now': now})
                else:
                    conn.execute(text('INSERT INTO smart_collections VALUES(:id,:label,:description,:mode,:rules,:now,:now)'),
                        {'id': identifier, 'label': label, 'mode': mode, 'description': description, 'rules': json.dumps(rules, ensure_ascii=False), 'now': now})
        except IntegrityError:
            raise ValueError('這個模式已有同名集合，請使用不同名稱。') from None
        CatalogService.mark_browse_data_changed(self.database)
        return self.get(identifier)

    def delete(self, key):
        from .browse import CatalogService
        self.get(key)
        with self.database.write_transaction() as conn:
            conn.execute(text('DELETE FROM directory_preferences WHERE target=:id'), {'id': key})
            conn.execute(text('DELETE FROM smart_collections WHERE id=:id'), {'id': key})
        CatalogService.mark_browse_data_changed(self.database)

    def predicate(self, collection, *, sources, eagle_allowed, archive):
        from .browse import CATALOG_BROWSE_CACHE_COMPONENT
        key = json.dumps([collection.mode, collection.rules, list(sources), eagle_allowed, archive,
                          datetime.now(timezone.utc).date().isoformat() if collection.rules.get('relative_days') else ''], sort_keys=True)
        with self.database.engine.connect() as conn:
            revision = conn.execute(text('SELECT metadata_json FROM runtime_state WHERE component=:key'),
                                    {'key': CATALOG_BROWSE_CACHE_COMPONENT}).scalar() or ''
        with _MEMBERSHIP_LOCK:
            cached = _MEMBERSHIPS.get(self.database)
            if not cached or cached[0] != revision:
                cached = (revision, OrderedDict())
                _MEMBERSHIPS[self.database] = cached
            entries = cached[1]
            if key not in entries:
                sql, params = self._membership_query(collection, sources=sources, eagle_allowed=eagle_allowed, archive=archive)
                with self.database.engine.connect() as conn:
                    ids = list(conn.execute(text(sql), params).scalars())
                entries[key] = json.dumps(ids)
                while len(entries) > 1 and (len(entries) > 128 or sum(map(len, entries.values())) > 16 * 1024 * 1024):
                    entries.popitem(last=False)
            entries.move_to_end(key)
            return 'i.id IN (SELECT value FROM json_each(:smart_collection_ids))', {'smart_collection_ids': entries[key]}

    def _membership_query(self, collection, *, sources, eagle_allowed, archive):
        from .browse import CatalogService
        from .targets import BrowseTargetService
        rules = collection.rules
        filters = {**rules['filters']}
        relative_days = rules.get('relative_days')
        if relative_days:
            since = (datetime.now(timezone.utc).date() - timedelta(days=relative_days)).isoformat()
            filters['added_from'] = max(filters.get('added_from') or '', since)
        active = [source for source in sources if source in filters.get('sources', CATALOG_SOURCES)
                  and (source != 'eagle' or eagle_allowed)]
        if not active:
            return 'SELECT id FROM catalog_items WHERE 0', {}
        filters['sources'] = active
        service = CatalogService(self.database)
        if not rules['keywords'] and not rules['folders']:
            # One conjunctive query replaces repeated whole-scope subqueries
            # for the common tag / classification / date-only case.
            query = CatalogQuery.create(**{**filters,'mode':collection.mode,
                'tags':rules['tags'],'tag_mode':rules['tag_mode']})
            # For short rolling ranges, start from dates before looking up
            # visibility and origins through the larger mode index.
            return service.membership_query(
                query, prefer_capture_index=bool(relative_days and relative_days <= 30),
            )
        bindings, clauses = {}, []

        def scoped(sql, params):
            prefix = f'sc{len(clauses)}_'
            clauses.append(None)
            bindings.update({prefix + key: value for key, value in params.items()})
            return re.sub(r':([a-zA-Z_]\w*)', lambda match: ':' + prefix + match[1], sql)

        def query_clause(query):
            sql, params = service.membership_query(query)
            return 'i.id IN (' + scoped(sql, params) + ')'

        # Keep the mode, source and rule filters in one item scan. The tag,
        # keyword and folder groups still use their own source-specific sets.
        base, base_params = service.membership_query(
            CatalogQuery.create(**{**filters, 'mode': collection.mode}),
        )
        groups = []
        if rules['keywords']:
            sql, params = service.keyword_membership_query(
                rules['keywords'], attribute_scope=filters.get('attribute_scope', 'effective'),
            )
            groups.append('i.id IN (' + scoped(sql, params) + ')')
        if rules['tags']:
            groups.append(query_clause(CatalogQuery.create(tags=rules['tags'], tag_mode=rules['tag_mode'], sources=active, archive=archive)))
        if rules['folders']:
            folder_clauses = []
            for folder in rules['folders']:
                if folder.startswith('bookmarks_folder:'):
                    clause = query_clause(CatalogQuery.create(folder=folder.partition(':')[2], sources=active, archive=archive))
                else:
                    sql, params = BrowseTargetService(self.database).predicate(folder, sources=active, eagle_allowed=eagle_allowed, archive=archive)
                    clause = scoped(sql, params)
                folder_clauses.append('(' + clause + ')')
            groups.append('(' + ' OR '.join(folder_clauses) + ')')
        group_sql = (' AND ' if rules['match'] == 'all' else ' OR ').join(groups) or '1=1'
        return f'{base} AND ({group_sql})', {**base_params, **bindings}

    def member_ids(self, collection, *, sources, eagle_allowed, archive='active'):
        """The same revision-bound membership used by Catalog SQL, for aggregations."""
        _sql, params = self.predicate(collection, sources=sources, eagle_allowed=eagle_allowed, archive=archive)
        return frozenset(json.loads(params['smart_collection_ids']))

    def from_query(self, query):
        """Capture real Navigator filters; nested Collections are deliberately rejected."""
        from .targets import BrowseTarget
        rules = empty_rules()
        rules['keywords'] = [query.q] if query.q else []
        rules['tags'], rules['tag_mode'], rules['match'] = list(query.tags), query.tag_mode, 'all'
        if query.target and BrowseTarget.parse(query.target).kind == 'collection':
            raise ValueError('請從「我的收藏」設定條件後建立；不支援巢狀 Collection。')
        rules['filters'] = query.filter_dict(exclude=SEARCH_KEYS)
        return rules

    def folder_options(self):
        """Offer indexed locations, plus the current library's persisted Eagle tree."""
        options = {}
        with self.database.engine.connect() as conn:
            rows = conn.execute(text('''SELECT DISTINCT source_kind,source_path,detail_uri,
                CASE WHEN json_valid(metadata_json) THEN json_extract(metadata_json,'$.folder_path') END folder_path
                FROM catalog_origins WHERE stale=0 AND source_kind IN ('bookmarks','local')''')).mappings()
            for row in rows:
                if row['source_kind'] == 'bookmarks':
                    parts = str(row['folder_path'] or '').split(' / ')
                    for end in range(1, len(parts) + 1):
                        path = ' / '.join(parts[:end])
                        if path:
                            options['bookmarks_folder:' + path] = '書籤 · ' + path
                else:
                    root = 'internal' if 'src=internal' in str(row['detail_uri']) else 'external'
                    parts = str(row['source_path'] or '').split('/')[:-1]
                    for end in range(1, len(parts) + 1):
                        path = '/'.join(parts[:end])
                        if path:
                            options[f'local_folder:{root}:{path}'] = '本機 · ' + root + ' / ' + path
            raw = conn.execute(text("SELECT metadata_json FROM runtime_state WHERE component='eagle_mode_folders'")).scalar()
            library = conn.execute(text("SELECT source_signature FROM catalog_sync_state WHERE source_kind='eagle'")).scalar()
        snapshot = json.loads(raw) if raw else {}
        folders = snapshot.get('folders', {}) if snapshot.get('library') == library else {}
        for key, folder in folders.items():
            trail, seen, current = [], set(), key
            while current in folders and current not in seen:
                seen.add(current)
                trail.append(folders[current]['name'])
                current = folders[current].get('parent_id')
            options[f'eagle_tree:{library}:{key}'] = 'Eagle · ' + ' / '.join(reversed(trail))
        return sorted(options.items(), key=lambda entry: entry[1].casefold())
