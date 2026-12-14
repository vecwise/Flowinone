"""One mutually exclusive, source-independent browse classification.

Manual override > explicit source field > H evidence > music evidence > non-H.
Rules inspect exact tags/folder segments/domains, never infer H from names,
nationality, free text, or a video's mere existence. Unknown defaults to non-H,
as explicitly requested by the owner. Management retains the entire inventory.
"""
from copy import deepcopy
from functools import lru_cache
import json
import re
from threading import RLock
from urllib.parse import urlsplit
from weakref import WeakKeyDictionary

from flask import g, has_request_context
from sqlalchemy import text

MODES = (('non-h', 'non-H'), ('h', 'H'), ('music', 'music'))
MODE_LABELS = dict(MODES)
RULES_COMPONENT = 'browse_mode_rules'
DEFAULT_RULES = {
    'h': {'tags': ['h', 'mode:h', 'nsfw', 'adult', '成人', '18+', '有碼', '無碼', '有码', '无码', 'uncensored', 'censored'],
          'folders': ['h', 'nsfw', 'adult', '成人', '18+'], 'domains': []},
    'music': {'tags': ['music', 'mode:music', '音樂', '音乐'],
              'folders': ['music', '音樂', '音乐'], 'domains': ['music.youtube.com', 'open.spotify.com', 'music.apple.com', 'soundcloud.com', 'bandcamp.com']},
}
AUDIO_PATTERN = r'(?i)\.(?:mp3|flac|wav|m4a|aac|ogg|opus|aiff|aif|wma)(?:$|[?#])'
_SNAPSHOTS = WeakKeyDictionary()
_SNAPSHOT_LOCK = RLock()


@lru_cache(maxsize=4096)
def mode_hostname(value):
    try:
        parsed = urlsplit(str(value or ''))
        return (parsed.hostname or '').lower() if parsed.scheme in {'http', 'https'} else ''
    except ValueError:
        return ''


def normalize_mode(value):
    value = str(value or '').strip().lower()
    if value not in MODE_LABELS:
        raise ValueError('請選擇 music、H 或 non-H。')
    return value


class ModeService:
    def __init__(self, database):
        self.database = database

    def rules(self):
        cache = g.setdefault('browse_mode_rules', {}) if has_request_context() else {}
        key = str(self.database.path)
        if key not in cache:
            with self.database.engine.connect() as conn:
                raw = conn.execute(text('SELECT metadata_json FROM runtime_state WHERE component=:key'),
                                   {'key': RULES_COMPONENT}).scalar()
            cache[key] = self.validate_rules(json.loads(raw)) if raw else deepcopy(DEFAULT_RULES)
        return cache[key]

    @staticmethod
    def validate_rules(rules):
        if not isinstance(rules, dict) or set(rules) != {'h', 'music'}:
            raise ValueError('模式規則格式不正確。')
        cleaned = {}
        for mode, group in rules.items():
            if not isinstance(group, dict) or set(group) != {'tags', 'folders', 'domains'}:
                raise ValueError('模式規則需要標籤、資料夾及網域。')
            cleaned[mode] = {}
            for kind, values in group.items():
                if not isinstance(values, list) or len(values) > 100 or any(not isinstance(v, str) or len(v) > 160 for v in values):
                    raise ValueError('每種模式規則最多 100 筆，每筆最多 160 字。')
                values = list(dict.fromkeys(' '.join(v.strip().casefold().split()) for v in values if v.strip()))
                if kind == 'domains' and any(not re.fullmatch(r'[a-z0-9]+(?:[.-][a-z0-9]+)*', v) for v in values):
                    raise ValueError('網域請只填名稱，例如 music.youtube.com，不含網址或路徑。')
                if kind == 'folders' and any('/' in v or '\\' in v for v in values):
                    raise ValueError('資料夾規則填完整的一層名稱；會包含其子資料夾。')
                cleaned[mode][kind] = values
        return cleaned

    def save_rules(self, rules):
        from .browse import CatalogService
        from src.flowinone.resource_library.models import utc_now_text
        rules = self.validate_rules(rules)
        with self.database.write_transaction() as conn:
            conn.execute(text('''INSERT INTO runtime_state(component,heartbeat_at,metadata_json)
                VALUES(:key,:now,:rules) ON CONFLICT(component) DO UPDATE SET
                heartbeat_at=excluded.heartbeat_at,metadata_json=excluded.metadata_json'''),
                {'key': RULES_COMPONENT, 'now': utc_now_text(), 'rules': json.dumps(rules, ensure_ascii=False)})
        if has_request_context():
            g.pop('browse_mode_rules', None)
        CatalogService.mark_browse_data_changed(self.database)

    def predicate(self, mode, alias='i'):
        """Reuse a revision-bound partition across page/count/facet/tree queries.

        Classification is independent of selected sources. Sync, overrides and
        rule edits already advance the durable Catalog revision across workers.
        Candidate-limited checks still use the direct expression below.
        """
        mode = normalize_mode(mode)
        if not re.fullmatch('[a-z_]+', alias):
            raise ValueError('Invalid SQL alias')
        from .browse import CATALOG_BROWSE_CACHE_COMPONENT
        with self.database.engine.connect() as conn:
            revision = conn.execute(text('SELECT metadata_json FROM runtime_state WHERE component=:key'),
                                    {'key': CATALOG_BROWSE_CACHE_COMPONENT}).scalar() or ''
        with _SNAPSHOT_LOCK:
            cached = _SNAPSHOTS.get(self.database)
            if not cached or cached[0] != revision:
                expression, bindings = self.expression()
                groups = {key: [] for key in MODE_LABELS}
                with self.database.engine.connect() as conn:
                    for item_id, item_mode in conn.execute(text(f'SELECT i.id,({expression}) FROM catalog_items i'), bindings):
                        groups[item_mode].append(item_id)
                entries = {}
                for key, values in groups.items():
                    other = [item for other_mode, items in groups.items() if other_mode != key for item in items]
                    excluded = len(other) < len(values)
                    entries[key] = ('NOT IN' if excluded else 'IN', json.dumps(other if excluded else values))
                cached = (revision, entries)
                _SNAPSHOTS[self.database] = cached
            operator, ids_json = cached[1][mode]
        return f'{alias}.id {operator} (SELECT value FROM json_each(:mode_partition_ids))', {'mode_partition_ids': ids_json}

    def resolved(self, item_id):
        expression, params = self.expression()
        with self.database.engine.connect() as conn:
            value = conn.execute(text(f'SELECT ({expression}) FROM catalog_items i WHERE i.id=:mode_item_id'),
                                 {**params, 'mode_item_id': item_id}).scalar()
        return MODE_LABELS.get(value, 'non-H')

    def expression(self, alias='i'):
        """Return a SQL CASE expression with parameter bindings for any item alias."""
        if not re.fullmatch('[a-z_]+', alias):
            raise ValueError('Invalid SQL alias')
        rules, params = self.rules(), {}
        predicates = {}
        for mode, group in rules.items():
            params[f'mode_{mode}_tags'] = json.dumps(group['tags'], ensure_ascii=False)
            params[f'mode_{mode}_domains'] = json.dumps(group['domains'])
            params[f'mode_{mode}_folder'] = (r'(?i)(?:^|[/\\])\s*(?:' + '|'.join(re.escape(v) for v in group['folders']) + r')\s*(?:[/\\]|$)') if group['folders'] else r'(?!)'
            params[f'mode_{mode}_eagle_folders'] = json.dumps(self.eagle_folder_ids(group['folders']))
            tags = f'''EXISTS(SELECT 1 FROM catalog_item_tags mt JOIN catalog_tags mtag ON mtag.id=mt.tag_id
                WHERE mt.catalog_item_id={alias}.id AND mtag.normalized_name IN (SELECT value FROM json_each(:mode_{mode}_tags)))'''
            # Only the hostname component matches; paths and lookalike domains cannot qualify.
            domain = "flowinone_mode_hostname(mo.original_url)"
            origins = f'''EXISTS(SELECT 1 FROM catalog_origins mo WHERE mo.catalog_item_id={alias}.id AND mo.stale=0 AND (
                (COALESCE(mo.source_path,'') || '/' || CASE WHEN json_valid(mo.metadata_json)
                    THEN COALESCE(json_extract(mo.metadata_json,'$.folder_path'),'') ELSE '' END) REGEXP :mode_{mode}_folder
                OR {domain} IN (SELECT value FROM json_each(:mode_{mode}_domains))
                OR (mo.source_kind='eagle' AND json_valid(mo.metadata_json) AND (
                    json_extract(mo.metadata_json,'$.folder_id') IN (SELECT value FROM json_each(:mode_{mode}_eagle_folders))
                    OR EXISTS(SELECT 1 FROM json_each(CASE WHEN json_type(mo.metadata_json,'$.folders')='array'
                        THEN json_extract(mo.metadata_json,'$.folders') ELSE '[]' END) mf
                        WHERE CASE WHEN mf.type='text' THEN mf.value ELSE COALESCE(json_extract(mf.value,'$.id'),json_extract(mf.value,'$.folderId'),json_extract(mf.value,'$.folder_id')) END
                        IN (SELECT value FROM json_each(:mode_{mode}_eagle_folders)))
                ))
            ))'''
            predicates[mode] = f'({tags} OR {origins})'
        params['mode_audio_pattern'] = AUDIO_PATTERN
        music = f"({predicates['music']} OR {alias}.item_type='audio' OR EXISTS(SELECT 1 FROM catalog_origins ma WHERE ma.catalog_item_id={alias}.id AND ma.stale=0 AND ((COALESCE(ma.source_path,'') || '?' || COALESCE(ma.original_url,'')) REGEXP :mode_audio_pattern OR (json_valid(ma.metadata_json) AND lower(json_extract(ma.metadata_json,'$.ext')) IN ('mp3','flac','wav','m4a','aac','ogg','opus','aiff','aif','wma')))))"
        explicit = f'''(SELECT lower(json_extract(mv.values_json,'$[0]')) FROM catalog_field_values mv
            WHERE mv.catalog_item_id={alias}.id AND mv.field_key='browse_mode' AND mv.source!='user'
            AND lower(json_extract(mv.values_json,'$[0]')) IN ('h','music','non-h')
            ORDER BY CASE lower(json_extract(mv.values_json,'$[0]')) WHEN 'h' THEN 0 WHEN 'music' THEN 1 ELSE 2 END LIMIT 1)'''
        source_mode = f'''(SELECT lower(json_extract(ms.metadata_json,'$.browse_mode')) FROM catalog_origins ms
            WHERE ms.catalog_item_id={alias}.id AND ms.stale=0 AND json_valid(ms.metadata_json)
            AND lower(json_extract(ms.metadata_json,'$.browse_mode')) IN ('h','music','non-h')
            ORDER BY CASE lower(json_extract(ms.metadata_json,'$.browse_mode')) WHEN 'h' THEN 0 WHEN 'music' THEN 1 ELSE 2 END LIMIT 1)'''
        inherited = f'''(SELECT lower(json_extract(av.values_json,'$[0]')) FROM catalog_album_members am
            JOIN catalog_items ap ON ap.id=am.album_id JOIN catalog_field_values av ON av.catalog_item_id=am.album_id
            WHERE am.member_id={alias}.id AND ap.is_deleted=0 AND av.field_key='browse_mode'
            AND lower(json_extract(av.values_json,'$[0]')) IN ('h','music','non-h')
            AND (av.source='user' OR NOT EXISTS(SELECT 1 FROM catalog_field_values au
                WHERE au.catalog_item_id=am.album_id AND au.field_key='browse_mode' AND au.source='user'))
            ORDER BY CASE lower(json_extract(av.values_json,'$[0]')) WHEN 'h' THEN 0 WHEN 'music' THEN 1 ELSE 2 END LIMIT 1)'''
        manual = f'''(SELECT COALESCE(lower(json_extract(mu.values_json,'$[0]')),'non-h') FROM catalog_field_values mu
            WHERE mu.catalog_item_id={alias}.id AND mu.field_key='browse_mode' AND mu.source='user')'''
        adult_field = f'''EXISTS(SELECT 1 FROM catalog_field_values mc WHERE mc.catalog_item_id={alias}.id
            AND mc.field_key='censorship' AND (mc.source='user' OR NOT EXISTS(SELECT 1 FROM catalog_field_values cu
                WHERE cu.catalog_item_id={alias}.id AND cu.field_key='censorship' AND cu.source='user'))
            AND (instr(mc.values_json,'有碼')>0 OR instr(mc.values_json,'無碼')>0))'''
        return f"COALESCE({manual},{explicit},{source_mode},{inherited},CASE WHEN {predicates['h']} OR {adult_field} THEN 'h' WHEN {music} THEN 'music' ELSE 'non-h' END)", params

    def eagle_folder_ids(self, names):
        """Use a persisted, library-bound snapshot; never contact Eagle in a query."""
        cache = g.setdefault('mode_eagle_snapshot', {}) if has_request_context() else {}
        key = str(self.database.path)
        if key not in cache:
            with self.database.engine.connect() as conn:
                raw = conn.execute(text("SELECT metadata_json FROM runtime_state WHERE component='eagle_mode_folders'")).scalar()
                library = conn.execute(text("SELECT source_signature FROM catalog_sync_state WHERE source_kind='eagle'")).scalar()
            snapshot = json.loads(raw) if raw else {}
            cache[key] = snapshot.get('folders', {}) if snapshot.get('library') == library else {}
        folders = cache[key]
        from .folders import descendants
        found = set()
        for folder_id, folder in folders.items():
            if str(folder.get('name', '')).strip().casefold() in names:
                found.update(descendants(folders, folder_id))
        return sorted(found)

    def matching_ids(self, ids, mode):
        mode = normalize_mode(mode)
        if not ids:
            return set()
        found = set()
        expression, bindings = self.expression()
        for start in range(0, len(ids), 300):
            chunk = ids[start:start + 300]
            params = {**bindings, 'active_mode': mode, **{f'mid{n}': value for n, value in enumerate(chunk)}}
            marks = ','.join(f':mid{n}' for n in range(len(chunk)))
            with self.database.engine.connect() as conn:
                found.update(conn.execute(text(f'SELECT i.id FROM catalog_items i WHERE i.id IN ({marks}) AND ({expression})=:active_mode'), params).scalars())
        return found

    def record_mode(self, record):
        """Classify unindexed source records with the same conservative rules."""
        raw_mode = record.get('browse_mode')
        if str(raw_mode or '').lower() in MODE_LABELS:
            return str(raw_mode).lower()
        tags = record.get('tags') or record.get('tag_names') or []
        if isinstance(tags, str):
            tags = [tags]
        tags = {' '.join(str(value).casefold().split()) for value in tags}
        path = str(record.get('folder_path') or record.get('path_display') or record.get('relative_path') or record.get('source_path') or '')
        kind = record.get('media_type') or record.get('item_type') or ''
        if kind in {'folder', 'tag'}:
            path += '/' + str(record.get('name') or record.get('title') or '')
        parts = {part.strip().casefold() for part in re.split(r'[/\\]', path) if part.strip()}
        hostname = mode_hostname(record.get('original_url') or record.get('url'))
        for mode in ('h', 'music'):
            group = self.rules()[mode]
            if tags.intersection(group['tags']) or parts.intersection(group['folders']) or hostname.lower() in group['domains']:
                return mode
        if kind == 'audio' or re.search(AUDIO_PATTERN, path + '?' + str(record.get('original_url') or record.get('url') or '')):
            return 'music'
        return 'non-h'

    def filter_records(self, records, source, mode):
        """Use canonical classification for indexed records, fallback for new ones.

        Folder/tag cards use neutral covers so a representative item from a
        different mode cannot leak into a source's navigation directory.
        """
        from src.flowinone.resource_library.canonical import normalize_resource_url
        mode = normalize_mode(mode)
        if not records:
            return []
        keys = set()
        for record in records:
            keys.update(str(record.get(key) or '') for key in ('id', 'source_key', 'relative_path', 'source_path'))
            value = record.get('original_url') or record.get('url')
            if str(value or '').startswith(('http://', 'https://')):
                try:
                    keys.add(normalize_resource_url(value))
                except ValueError:
                    pass
        keys.discard('')
        with self.database.engine.connect() as conn:
            rows = conn.execute(text('''SELECT o.catalog_item_id,o.source_key,o.source_path,o.original_url,
                CASE WHEN json_valid(o.metadata_json) THEN json_extract(o.metadata_json,'$.folder_id') END folder_id
                FROM catalog_origins o WHERE o.source_kind=:source AND o.stale=0 AND
                (o.catalog_item_id IN (SELECT value FROM json_each(:keys)) OR o.source_key IN (SELECT value FROM json_each(:keys)) OR o.source_path IN (SELECT value FROM json_each(:keys))
                OR o.original_url IN (SELECT value FROM json_each(:keys))
                OR (json_valid(o.metadata_json) AND json_extract(o.metadata_json,'$.folder_id') IN (SELECT value FROM json_each(:keys))))'''),
                {'source': source, 'keys': json.dumps(sorted(keys))}).mappings().all()
        by_key = {}
        for row in rows:
            for key in ('catalog_item_id', 'source_key', 'source_path', 'original_url', 'folder_id'):
                if row[key]:
                    by_key.setdefault(str(row[key]), set()).add(row['catalog_item_id'])
        allowed = self.matching_ids(list({row['catalog_item_id'] for row in rows}), mode)
        filtered = []
        for record in records:
            identifiers = [str(record.get(key) or '') for key in ('id', 'source_key', 'relative_path', 'source_path')]
            value = record.get('original_url') or record.get('url')
            if str(value or '').startswith(('http://', 'https://')):
                try:
                    identifiers.append(normalize_resource_url(value))
                except ValueError:
                    pass
            indexed = set().union(*(by_key.get(key, set()) for key in identifiers))
            if (indexed and indexed.intersection(allowed)) or (not indexed and self.record_mode(record) == mode):
                if (record.get('media_type') or record.get('item_type')) in {'folder', 'tag'}:
                    record = {**record, 'thumbnail_route': '/static/collection_' + ('non_h' if mode == 'non-h' else mode) + '.svg'}
                filtered.append(record)
        return filtered

    def require_origin(self, source, key, mode, fallback=None):
        from flask import abort
        records = [{'id': key, **(fallback or {})}]
        if not self.filter_records(records, source, mode):
            abort(404, description='這個項目不在目前瀏覽模式中。請先切換模式。')
