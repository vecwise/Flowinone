"""Persist NSFW/General classification and support legacy Music folder queries."""
from copy import deepcopy
from functools import lru_cache
import json
import re
from urllib.parse import urlsplit

from flask import g, has_request_context
from sqlalchemy import text

from src.flowinone.identifiers import utc_now_text
from .mode_compat import LEGACY_MODES, HASH_MODES

MODES = (('general', 'General'), ('nsfw', 'NSFW'), ('music', 'music'))
MODE_LABELS = dict(MODES)
RULES_COMPONENT = 'browse_mode_rules'
DEFAULT_RULES = {
    'nsfw': {'tags': ['h', 'mode:h', 'mode:nsfw', 'nsfw', 'adult', '成人', '18+', '有碼', '無碼', '有码', '无码', 'uncensored', 'censored'],
          'folders': ['h', 'nsfw', 'adult', '成人', '18+'], 'domains': []},
    'music': {'tags': ['music', 'mode:music', '音樂', '音乐'],
              'folders': ['music', '音樂', '音乐'], 'domains': ['music.youtube.com', 'open.spotify.com', 'music.apple.com', 'soundcloud.com', 'bandcamp.com']},
}
LOCAL_POLICY = 'nsfw'
DEFAULT_EAGLE_POLICY = 'nsfw'
DEFAULT_FOLDERS = {'nsfw': 'hin', 'music': 'music'}


def folder_pattern(name):
    # A single component matches at any depth. A full breadcrumb is root-relative.
    parts = [re.escape(part.strip()) for part in name.split('/')]
    prefix = r'(?i)^' if len(parts) > 1 else r'(?i)(?:^|/)'
    return prefix + r'\s*' + r'\s*/\s*'.join(parts) + r'\s*(?:/|$)'


def bookmark_membership(alias='i', *, archive=None):
    from .bookmark_archive import origin_archive_sql
    scope = f"AND {origin_archive_sql('bg', archive)}" if archive else ''
    return f"""EXISTS (SELECT 1 FROM catalog_origins bg WHERE bg.catalog_item_id={alias}.id
        AND bg.source_kind='bookmarks' AND bg.stale=0 {scope}
        AND CASE WHEN json_valid(bg.metadata_json) THEN json_extract(bg.metadata_json,'$.folder_path') END
        REGEXP :bookmark_group)"""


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
        raise ValueError('請選擇 music、NSFW 或 General。')
    return value


class ModeService:
    def __init__(self, database):
        self.database = database

    def rules(self):
        cache = g.setdefault('browse_mode_rules', {}) if has_request_context() else {}
        key = str(self.database.path)
        if key not in cache:
            with self.database.engine.connect() as conn:
                cache[key] = self._load_rules(conn)
        return cache[key]

    @classmethod
    def _load_rules(cls, conn):
        raw = conn.execute(text('SELECT metadata_json FROM runtime_state WHERE component=:key'),
                           {'key': RULES_COMPONENT}).scalar()
        rules = json.loads(raw) if raw else deepcopy(DEFAULT_RULES)
        if 'h' in rules:
            rules['nsfw'] = rules.pop('h')
        return cls.validate_rules(rules)

    @staticmethod
    def validate_rules(rules):
        if not isinstance(rules, dict) or set(rules) != {'nsfw', 'music'}:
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

    @staticmethod
    def _folders(conn):
        raw = conn.exec_driver_sql("SELECT metadata_json FROM runtime_state WHERE component='navigator_folders'").scalar()
        folders = json.loads(raw) if raw else DEFAULT_FOLDERS.copy()
        if 'h' in folders:
            folders['nsfw'] = folders.pop('h')
        return folders

    def folders(self):
        with self.database.engine.connect() as conn:
            return self._folders(conn)

    def save_rules(self, rules, folders=None):
        from .browse import CatalogService
        rules = self.validate_rules(rules)
        if folders is not None and (folders.keys() != DEFAULT_FOLDERS.keys() or any(
            len(path) > 500 or any(not part.strip() for part in path.split('/')) for path in folders.values()
        )):
            raise ValueError('請填入完整的書籤資料夾名稱或路徑。')
        with self.database.write_transaction() as conn:
            if folders is not None:
                conn.execute(text("""INSERT INTO runtime_state(component,heartbeat_at,metadata_json)
                    VALUES('navigator_folders',:now,:data) ON CONFLICT(component) DO UPDATE SET
                    heartbeat_at=excluded.heartbeat_at,metadata_json=excluded.metadata_json"""),
                    {'now':utc_now_text(),'data':json.dumps(folders)})
            conn.execute(text('''INSERT INTO runtime_state(component,heartbeat_at,metadata_json)
                VALUES(:key,:now,:rules) ON CONFLICT(component) DO UPDATE SET
                heartbeat_at=excluded.heartbeat_at,metadata_json=excluded.metadata_json'''),
                {'key': RULES_COMPONENT, 'now': utc_now_text(), 'rules': json.dumps(rules, ensure_ascii=False)})
            CatalogService.mark_browse_data_changed(self.database, connection=conn)
        if has_request_context():
            g.pop('browse_mode_rules', None)

    def predicate(self, mode, alias='i'):
        if not re.fullmatch('[a-z_]+', alias):
            raise ValueError('Invalid SQL alias')
        if mode == 'music':
            return (f"({alias}.browse_mode='general' AND {bookmark_membership(alias)})",
                    {'bookmark_group': folder_pattern(self.folders()['music'])})
        return f'{alias}.browse_mode=:stored_browse_mode', {'stored_browse_mode': normalize_mode(mode)}

    def resolved(self, item_id):
        with self.database.engine.connect() as conn:
            value = conn.execute(text('SELECT browse_mode FROM catalog_items WHERE id=:id'),
                                 {'id': item_id}).scalar()
        return MODE_LABELS.get(value, 'General')

    def library_modes(self):
        with self.database.engine.connect() as conn:
            raw = conn.execute(text("SELECT metadata_json FROM runtime_state WHERE component='browse_mode_libraries'")).scalar()
        return json.loads(raw or '{}')

    def set_library_mode(self, library, mode):
        from .browse import CatalogService
        from .targets import BrowseTargetService
        if not re.fullmatch('[0-9a-f]{64}', library or '') or library != BrowseTargetService(self.database).eagle_library():
            raise ValueError('Eagle 資源庫已變更，請重新確認目前資源庫。')
        if mode:
            mode = normalize_mode(mode)
            if mode == 'music':
                raise ValueError('Music 模式僅適用於 Chrome 書籤。')
        with self.database.write_transaction() as conn:
            raw = conn.execute(text("SELECT metadata_json FROM runtime_state WHERE component='browse_mode_libraries'")).scalar()
            modes = json.loads(raw or '{}')
            modes[library] = mode or 'auto'
            conn.execute(text('''INSERT INTO runtime_state(component,heartbeat_at,metadata_json)
                VALUES('browse_mode_libraries',:now,:data) ON CONFLICT(component) DO UPDATE SET
                heartbeat_at=excluded.heartbeat_at,metadata_json=excluded.metadata_json'''),
                {'now':utc_now_text(),'data':json.dumps(modes)})
            CatalogService.mark_browse_data_changed(self.database, connection=conn)

    @classmethod
    def refresh(cls, conn, *, backfill=False):
        """Publish modes from the same transaction as their classification inputs."""
        if not backfill and not conn.exec_driver_sql('SELECT 1 FROM catalog_browse_mode_dirty LIMIT 1').scalar():
            return False
        expression, params = cls.expression(conn)
        # Migrations 0030, 0045 and 0046 call this code before 0047 changes the CHECK.
        if conn.exec_driver_sql("SELECT dflt_value FROM pragma_table_info('catalog_items') "
                                "WHERE name='browse_mode'").scalar() == "'non-h'":
            params.update(general_mode='non-h', nsfw_mode='h')
            params['local_policy'] = HASH_MODES.get(params['local_policy'])
            params['eagle_policy'] = HASH_MODES.get(params['eagle_policy'])
        scope = '' if backfill else 'WHERE i.id IN (SELECT item_id FROM catalog_browse_mode_dirty)'
        conn.execute(text(f'''WITH resolved AS MATERIALIZED (
            SELECT i.id, ({expression}) AS mode FROM catalog_items i {scope}
        )
        UPDATE catalog_items AS item SET browse_mode=resolved.mode
        FROM resolved WHERE item.id=resolved.id AND item.browse_mode<>resolved.mode'''), params)
        changed = bool(conn.exec_driver_sql('SELECT changes()').scalar())
        conn.exec_driver_sql('DELETE FROM catalog_browse_mode_dirty')
        return changed

    @classmethod
    def expression(cls, conn):
        """Compile the write-time classification for Catalog item alias i."""
        from src.flowinone.bookmarks.auto_tags import AUTO_TAG_SOURCE

        alias = 'i'
        rules = cls._load_rules(conn)
        params = {'general_mode': 'general', 'nsfw_mode': 'nsfw',
                  'bookmark_nsfw_folder': folder_pattern(cls._folders(conn)['nsfw'])}
        folders = cls.eagle_folders(conn)
        group = rules['nsfw']
        params['mode_nsfw_tags'] = json.dumps(group['tags'], ensure_ascii=False)
        params['mode_nsfw_domains'] = json.dumps(group['domains'])
        params['mode_nsfw_folder'] = (r'(?i)(?:^|[/\\])\s*(?:' + '|'.join(re.escape(v) for v in group['folders'])
                                   + r')\s*(?:[/\\]|$)') if group['folders'] else r'(?!)'
        nsfw_tags = f"""EXISTS(SELECT 1 FROM catalog_item_tags mt JOIN catalog_tags mtag ON mtag.id=mt.tag_id
            WHERE mt.catalog_item_id=i.id AND mt.source!='{AUTO_TAG_SOURCE}'
            AND mtag.normalized_name IN (SELECT value FROM json_each(:mode_nsfw_tags)))"""
        params['mode_nsfw_eagle_folders'] = json.dumps(cls.eagle_folder_ids(folders, rules['nsfw']['folders']))
        nsfw_origins = f'''EXISTS(SELECT 1 FROM catalog_origins mo WHERE mo.catalog_item_id={alias}.id AND mo.stale=0 AND (
                (COALESCE(mo.source_path,'') || '/' || CASE WHEN json_valid(mo.metadata_json)
                    THEN COALESCE(json_extract(mo.metadata_json,'$.folder_path'),'') ELSE '' END) REGEXP :mode_nsfw_folder
                OR flowinone_mode_hostname(mo.original_url) IN (SELECT value FROM json_each(:mode_nsfw_domains))
                OR (mo.source_kind='eagle' AND json_valid(mo.metadata_json) AND (
                    json_extract(mo.metadata_json,'$.folder_id') IN (SELECT value FROM json_each(:mode_nsfw_eagle_folders))
                    OR EXISTS(SELECT 1 FROM json_each(CASE WHEN json_type(mo.metadata_json,'$.folders')='array'
                        THEN json_extract(mo.metadata_json,'$.folders') ELSE '[]' END) mf
                        WHERE CASE WHEN mf.type='text' THEN mf.value ELSE COALESCE(json_extract(mf.value,'$.id'),json_extract(mf.value,'$.folderId'),json_extract(mf.value,'$.folder_id')) END
                        IN (SELECT value FROM json_each(:mode_nsfw_eagle_folders)))
                ))
            ))'''
        explicit = f'''(SELECT lower(json_extract(mv.values_json,'$[0]')) FROM catalog_field_values mv
            WHERE mv.catalog_item_id={alias}.id AND mv.field_key='browse_mode' AND mv.source!='user'
            AND lower(json_extract(mv.values_json,'$[0]')) IN (:nsfw_mode,:general_mode)
            ORDER BY lower(json_extract(mv.values_json,'$[0]'))=:nsfw_mode DESC LIMIT 1)'''
        source_mode = f'''(SELECT CASE lower(json_extract(ms.metadata_json,'$.browse_mode'))
                WHEN 'h' THEN :nsfw_mode WHEN 'non-h' THEN :general_mode
                ELSE lower(json_extract(ms.metadata_json,'$.browse_mode')) END FROM catalog_origins ms
            WHERE ms.catalog_item_id={alias}.id AND ms.stale=0 AND json_valid(ms.metadata_json)
            AND lower(json_extract(ms.metadata_json,'$.browse_mode')) IN (:nsfw_mode,:general_mode,'h','non-h')
            ORDER BY lower(json_extract(ms.metadata_json,'$.browse_mode')) IN (:nsfw_mode,'h') DESC LIMIT 1)'''
        inherited = f'''(SELECT lower(json_extract(av.values_json,'$[0]')) FROM catalog_album_members am
            JOIN catalog_items ap ON ap.id=am.album_id JOIN catalog_field_values av ON av.catalog_item_id=am.album_id
            WHERE am.member_id={alias}.id AND ap.is_deleted=0 AND av.field_key='browse_mode'
            AND lower(json_extract(av.values_json,'$[0]')) IN (:nsfw_mode,:general_mode)
            AND (av.source='user' OR NOT EXISTS(SELECT 1 FROM catalog_field_values au
                WHERE au.catalog_item_id=am.album_id AND au.field_key='browse_mode' AND au.source='user'))
            ORDER BY lower(json_extract(av.values_json,'$[0]'))=:nsfw_mode DESC LIMIT 1)'''
        manual = f'''(SELECT COALESCE(lower(json_extract(mu.values_json,'$[0]')),:general_mode) FROM catalog_field_values mu
            WHERE mu.catalog_item_id={alias}.id AND mu.field_key='browse_mode' AND mu.source='user'
            AND COALESCE(lower(json_extract(mu.values_json,'$[0]')),:general_mode) IN (:nsfw_mode,:general_mode))'''
        adult_field = f'''EXISTS(SELECT 1 FROM catalog_field_values mc WHERE mc.catalog_item_id={alias}.id
            AND mc.field_key='censorship' AND (mc.source='user' OR NOT EXISTS(SELECT 1 FROM catalog_field_values cu
                WHERE cu.catalog_item_id={alias}.id AND cu.field_key='censorship' AND cu.source='user'))
            AND (instr(mc.values_json,'有碼')>0 OR instr(mc.values_json,'無碼')>0))'''
        signature = conn.exec_driver_sql("""SELECT COALESCE(
            (SELECT source_signature FROM catalog_sync_state WHERE source_kind='eagle'),
            (SELECT json_extract(metadata_json,'$.signature') FROM runtime_state WHERE component='eagle_primary_library')
        )""").scalar()
        raw = conn.exec_driver_sql("SELECT metadata_json FROM runtime_state WHERE component='browse_mode_libraries'").scalar()
        policy = json.loads(raw or '{}').get(signature, DEFAULT_EAGLE_POLICY)
        policy = LEGACY_MODES.get(policy, policy)
        params['eagle_policy'] = policy if policy in ('nsfw', 'general') else None
        params['local_policy'] = LOCAL_POLICY
        local = """CASE WHEN EXISTS(SELECT 1 FROM catalog_origins lo WHERE lo.catalog_item_id=i.id
            AND lo.source_kind='local' AND lo.stale=0) THEN :local_policy END"""
        eagle = """CASE WHEN EXISTS(SELECT 1 FROM catalog_origins eo WHERE eo.catalog_item_id=i.id
            AND eo.source_kind='eagle' AND eo.stale=0) THEN :eagle_policy END"""
        bookmarks = """(SELECT CASE MAX(CASE WHEN
            (CASE WHEN json_valid(bo.metadata_json) THEN json_extract(bo.metadata_json,'$.folder_path') END)
            REGEXP :bookmark_nsfw_folder
            OR flowinone_mode_hostname(bo.original_url) IN (SELECT value FROM json_each(:mode_nsfw_domains))
            THEN 1 ELSE 0 END) WHEN 1 THEN :nsfw_mode WHEN 0 THEN :general_mode END
            FROM catalog_origins bo WHERE bo.catalog_item_id=i.id AND bo.source_kind='bookmarks' AND bo.stale=0)"""
        return f"""COALESCE({local},{bookmarks},{eagle},{manual},{explicit},{source_mode},{inherited},
            CASE WHEN {nsfw_tags} OR {nsfw_origins} OR {adult_field} THEN :nsfw_mode ELSE :general_mode END)""", params

    @staticmethod
    def eagle_folders(conn):
        raw = conn.execute(text("SELECT metadata_json FROM runtime_state WHERE component='eagle_mode_folders'")).scalar()
        library = conn.execute(text("SELECT source_signature FROM catalog_sync_state WHERE source_kind='eagle'")).scalar()
        snapshot = json.loads(raw) if raw else {}
        return snapshot.get('folders', {}) if snapshot.get('library') == library else {}

    @staticmethod
    def eagle_folder_ids(folders, names):
        from .folders import descendants
        found = set()
        for folder_id, folder in folders.items():
            if str(folder.get('name', '')).strip().casefold() in names:
                found.update(descendants(folders, folder_id))
        return sorted(found)

    def matching_ids(self, ids, mode):
        predicate, params = self.predicate(mode)
        if not ids:
            return set()
        with self.database.engine.connect() as conn:
            return set(conn.execute(text(f'''SELECT i.id FROM catalog_items i
                WHERE i.id IN (SELECT value FROM json_each(:mode_ids)) AND {predicate}'''),
                {**params, 'mode_ids': json.dumps(ids)}).scalars())

    def in_folder(self, record, key):
        if not hasattr(self, '_bookmark_paths'):
            self._bookmark_paths = self.folders()
        labels = record.get('folder_labels')
        path = '/'.join(labels) if isinstance(labels, (list, tuple)) else str(record.get('folder_path') or record.get('path_display') or '')
        return bool(re.search(folder_pattern(self._bookmark_paths[key]), path))

    def record_mode(self, record, source=None):
        """Classify unindexed source records with the same conservative rules."""
        if source == 'local' and LOCAL_POLICY:
            return LOCAL_POLICY
        if source == 'bookmarks':
            if self.in_folder(record, 'nsfw'):
                return 'nsfw'
            hostname = mode_hostname(record.get('original_url') or record.get('url'))
            return 'nsfw' if hostname and hostname in self.rules()['nsfw']['domains'] else 'general'
        if source == 'eagle':
            from .targets import BrowseTargetService
            if not hasattr(self, '_policy'):
                self._policy = self.library_modes().get(BrowseTargetService(self.database).eagle_library(), DEFAULT_EAGLE_POLICY)
            if self._policy in ('nsfw', 'general'):
                return self._policy
        raw_mode = str(record.get('browse_mode') or '').lower()
        raw_mode = LEGACY_MODES.get(raw_mode, raw_mode)
        if raw_mode in ('nsfw', 'general'):
            return raw_mode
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
        group = self.rules()['nsfw']
        if tags.intersection(group['tags']) or parts.intersection(group['folders']) or hostname in group['domains']:
            return 'nsfw'
        return 'general'

    def filter_records(self, records, source, mode):
        """Mode guard for source-owned details and recommendation records."""
        from .source_records import filter_source_records
        return filter_source_records(self.database, records, source, mode, mode_only=True)

    def require_origin(self, source, key, mode, fallback=None):
        from flask import abort
        records = [{'id': key, **(fallback or {})}]
        if not self.filter_records(records, source, mode):
            abort(404, description='這個項目不在目前瀏覽模式中。請先切換模式。')
