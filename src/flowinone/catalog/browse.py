"""Catalog search, facets, paging, state, and browse metadata cache."""

from __future__ import annotations

import base64
import json
import re
from collections import OrderedDict
from dataclasses import dataclass, replace
from threading import RLock
from typing import Any
from weakref import WeakKeyDictionary

from sqlalchemy import text

from src.flowinone.resource_library.database import ResourceDatabase
from src.flowinone.resource_library.models import new_id, utc_now_text

from .eagle_sync import EAGLE_SYNC_CURSOR_VERSION
from .eagle_library import EagleLibraryService
from .fts import CatalogSearchIndex
from .locking import database_is_locked
from .media import media_category, media_category_sql, media_override_sql
from .site_domains import EAGLE_ALBUM_SITE_DOMAINS_SQL, SITE_DOMAIN_SQL
from .user_state import write_user_action, user_state_transaction
from .query import CatalogQuery, _fts_query, _json, _search_terms
from .targets import BrowseTargetService
from .bookmark_archive import origin_archive_sql

CATALOG_BROWSE_CACHE_MAX_ENTRIES = 128
CATALOG_BROWSE_CACHE_COMPONENT = "catalog_browse_cache"
_MATCH_MARKER_START = "\x01"
_MATCH_MARKER_END = "\x02"
_MATCH_REASON_FIELDS = (
    ("title", "標題", "fts_matched_title"),
    ("tags", "標籤", "fts_matched_tags"),
    ("description", "描述", "fts_matched_description"),
    ("content", "擷取內容", "fts_matched_content"),
)


@dataclass(frozen=True)
class _CachedFacets:
    sources: tuple[tuple[str, int], ...]
    types: tuple[tuple[str, int], ...]
    tags: tuple[tuple[str, int], ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "sources": dict(self.sources),
            "types": dict(self.types),
            "tags": [
                {"name": name, "count": count}
                for name, count in self.tags
            ],
        }


@dataclass
class _BrowseCacheEntry:
    total: int | None = None
    facets: _CachedFacets | None = None
    explore_choices: tuple[tuple[str, int], ...] | None = None


class _CatalogBrowseCache:
    """Small LRU cache for expensive exact Navigator metadata."""

    def __init__(self, *, max_entries: int = CATALOG_BROWSE_CACHE_MAX_ENTRIES):
        self.max_entries = max(1, max_entries)
        self._entries: OrderedDict[str, _BrowseCacheEntry] = OrderedDict()
        self._revision = ""
        self._album_site_domains: dict[str, str] | None = None
        self._lock = RLock()

    def _prepare(self, revision: str) -> None:
        if revision != self._revision:
            self._entries.clear()
            self._album_site_domains = None
            self._revision = revision

    def _entry(self, key: str) -> _BrowseCacheEntry:
        entry = self._entries.pop(key, None)
        if entry is None:
            entry = _BrowseCacheEntry()
        self._entries[key] = entry
        while len(self._entries) > self.max_entries:
            self._entries.popitem(last=False)
        return entry

    def get_total(self, key: str, revision: str) -> int | None:
        with self._lock:
            self._prepare(revision)
            entry = self._entries.get(key)
            if entry is None:
                return None
            self._entries.move_to_end(key)
            return entry.total

    def store_total(self, key: str, revision: str, total: int) -> None:
        with self._lock:
            self._prepare(revision)
            self._entry(key).total = total

    def get_facets(self, key: str, revision: str) -> _CachedFacets | None:
        with self._lock:
            self._prepare(revision)
            entry = self._entries.get(key)
            if entry is None:
                return None
            self._entries.move_to_end(key)
            return entry.facets

    def store_facets(self, key: str, revision: str, facets: _CachedFacets) -> None:
        with self._lock:
            self._prepare(revision)
            self._entry(key).facets = facets

    def get_explore_choices(self, key, revision):
        with self._lock:
            self._prepare(revision)
            entry = self._entries.get(key)
            if entry is not None:
                self._entries.move_to_end(key)
                return entry.explore_choices
        return None

    def store_explore_choices(self, key, revision, choices):
        with self._lock:
            self._prepare(revision)
            self._entry(key).explore_choices = choices

    def album_site_domains(self, revision):
        with self._lock:
            self._prepare(revision)
            return self._album_site_domains

    def store_album_site_domains(self, revision, domains):
        with self._lock:
            self._prepare(revision)
            self._album_site_domains = domains

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._album_site_domains = None


_BROWSE_CACHES: WeakKeyDictionary[ResourceDatabase, _CatalogBrowseCache] = (
    WeakKeyDictionary()
)
_BROWSE_CACHES_LOCK = RLock()


def _browse_cache_for(database: ResourceDatabase) -> _CatalogBrowseCache:
    with _BROWSE_CACHES_LOCK:
        cache = _BROWSE_CACHES.get(database)
        if cache is None:
            cache = _CatalogBrowseCache()
            _BROWSE_CACHES[database] = cache
        return cache


class CatalogService:
    """Query the Catalog without exposing source-owned absolute paths."""

    def __init__(self, database: ResourceDatabase):
        self.database = database
        self._browse_cache = _browse_cache_for(database)

    def _eagle_allowed(self) -> bool:
        return EagleLibraryService(self.database).visibility()["allowed"]

    def _visibility_sql(self, alias="i") -> str:
        if self._eagle_allowed():
            return "1=1"
        return (f"(NOT EXISTS (SELECT 1 FROM catalog_origins eg WHERE eg.catalog_item_id={alias}.id "
                "AND eg.source_kind='eagle') OR EXISTS (SELECT 1 FROM catalog_origins other "
                f"WHERE other.catalog_item_id={alias}.id AND other.source_kind!='eagle' AND other.stale=0))")

    @staticmethod
    def mark_browse_data_changed(database: ResourceDatabase, *, connection=None) -> None:
        """Invalidate Catalog metadata in this and other application processes.

        Navigator requests may be served by a web process while synchronization
        happens in a worker process.  The persisted revision makes the next
        read in either process discard its local LRU entries; clearing here
        avoids even that one-request delay in the process that performed the
        mutation.
        """
        if connection is None:
            with database.write_transaction() as conn:
                CatalogService.mark_browse_data_changed(database, connection=conn)
            return
        revision = json.dumps({"revision": new_id()}, separators=(",", ":"))
        connection.execute(
            text(
                """
                INSERT INTO runtime_state(component,heartbeat_at,metadata_json)
                VALUES(:component,:now,:revision)
                ON CONFLICT(component) DO UPDATE SET
                    heartbeat_at=excluded.heartbeat_at,
                    metadata_json=excluded.metadata_json
                """
            ),
            {
                "component": CATALOG_BROWSE_CACHE_COMPONENT,
                "now": utc_now_text(),
                "revision": revision,
            },
        )
        _browse_cache_for(database).clear()

    def _browse_revision(self) -> str:
        with self.database.engine.connect() as conn:
            return str(
                conn.execute(
                    text(
                        "SELECT metadata_json FROM runtime_state "
                        "WHERE component=:component"
                    ),
                    {"component": CATALOG_BROWSE_CACHE_COMPONENT},
                ).scalar()
                or ""
            )

    def _browse_cache_context(self, query: CatalogQuery) -> tuple[str, str]:
        """Return a filter key and the durable Catalog mutation revision."""
        return query.filter_signature() + f":eagle={self._eagle_allowed()}", self._browse_revision()

    def eagle_album_site_domains(self, query: CatalogQuery, *, eagle_allowed: bool) -> dict[str, str]:
        if not eagle_allowed or query.media not in {'', 'album'}:
            return {}
        revision = self._browse_revision()
        domains = self._browse_cache.album_site_domains(revision)
        if domains is None:
            with self.database.engine.connect() as conn:
                domains = dict(conn.execute(text(EAGLE_ALBUM_SITE_DOMAINS_SQL)).tuples().all())
            self._browse_cache.store_album_site_domains(revision, domains)
        return domains

    def count(self) -> int:
        visibility = self._visibility_sql()
        with self.database.engine.connect() as conn:
            return int(conn.execute(text(f"SELECT COUNT(*) FROM catalog_items i WHERE is_deleted=0 AND {visibility}")).scalar() or 0)

    def folder_children(self, parent: str = "", *, limit: int = 24, archive: str = "active", context: CatalogQuery | None = None) -> list[dict[str, Any]]:
        """Show direct Chrome folder children while counting bookmarked items below them."""
        parent = parent.strip()[:500]
        context_clause, context_params = '1=1', {}
        if context and context.channel:
            from .workbench import _mode_sql
            context_clause, context_params = _mode_sql(self.database, context.mode, context.channel)
            if 'bookmarks' not in context.sources:
                return []
        with self.database.engine.connect() as conn:
            rows = conn.execute(text(f"""
                WITH folders AS (
                    SELECT o.catalog_item_id AS item_id,
                           CASE WHEN json_valid(o.metadata_json)
                                THEN COALESCE(json_extract(o.metadata_json, '$.folder_path'), '')
                                ELSE '' END AS path
                    FROM catalog_origins o
                    JOIN catalog_items i ON i.id=o.catalog_item_id AND i.is_deleted=0
                    LEFT JOIN item_user_state state ON state.catalog_item_id=i.id
                    WHERE o.source_kind='bookmarks' AND o.stale=0 AND COALESCE(state.hidden,0)=0
                      AND {origin_archive_sql('o', archive)}
                      AND {context_clause}
                ), descendants AS (
                    SELECT item_id,
                           CASE WHEN :parent='' THEN path
                                ELSE substr(path, length(:parent)+4) END AS remainder
                    FROM folders
                    WHERE :parent='' OR substr(path,1,length(:parent)+3)=:parent||' / '
                ), children AS (
                    SELECT item_id,
                           CASE WHEN instr(remainder,' / ')>0
                                THEN substr(remainder,1,instr(remainder,' / ')-1)
                                ELSE remainder END AS name
                    FROM descendants WHERE remainder!=''
                )
                SELECT name,COUNT(DISTINCT item_id) AS item_count
                FROM children WHERE name!=''
                GROUP BY name ORDER BY item_count DESC,name COLLATE NOCASE LIMIT :limit
            """), {"parent": parent, "limit": max(1, min(limit, 100)), **context_params}).mappings()
            return [
                {"name": row["name"], "path": f"{parent} / {row['name']}" if parent else row["name"], "count": row["item_count"]}
                for row in rows
            ]

    @staticmethod
    def _decode_cursor(query: CatalogQuery) -> dict[str, Any] | None:
        if not query.cursor:
            return None
        try:
            raw = base64.urlsafe_b64decode(query.cursor + "=" * (-len(query.cursor) % 4))
            payload = json.loads(raw)
            if payload.get("signature") != query.signature():
                raise ValueError("cursor 與目前查詢不相符")
            return payload
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError("無效的 Catalog cursor") from exc

    @staticmethod
    def _encode_cursor(query: CatalogQuery, sort_value: Any, item_id: str, **metadata) -> str:
        raw = json.dumps({"signature": query.signature(), "sort": sort_value, "id": item_id, **metadata}, separators=(",", ":")).encode()
        return base64.urlsafe_b64encode(raw).decode().rstrip("=")

    @staticmethod
    def _row(row: Any) -> dict[str, Any]:
        result = dict(row)
        result["media_category"] = media_category(result.get("item_type"), result.get("original_url"), result.pop('media_category_override', None))
        match_reason = None
        for field, label, key in _MATCH_REASON_FIELDS:
            value = str(result.pop(key, "") or "")
            if _MATCH_MARKER_START not in value:
                continue
            excerpt = " ".join(
                value.replace(_MATCH_MARKER_START, "")
                .replace(_MATCH_MARKER_END, "")
                .split()
            )
            match_reason = {
                "field": field,
                "label": label,
                "excerpt": excerpt[:360],
            }
            break
        result["tags"] = [tag for tag in str(result.pop("tag_names", "") or "").split("\x1f") if tag]
        result["sources"] = [source for source in str(result.pop("source_names", "") or "").split(",") if source]
        result["favorite"] = bool(result.get("favorite"))
        result["hidden"] = bool(result.get("hidden"))
        result["metadata"] = _json(result.pop("metadata_json", "{}"), {})
        if match_reason:
            result["match_reason"] = match_reason
        return result

    def membership_query(self, query: CatalogQuery, *, topic_search=False):
        """Compile an unpaged item set with the same filters as Navigator."""
        joins, conditions, params, _rank, _match, prefix, _eagle = self._selection_plan(query, topic_search=topic_search)
        return f"{prefix} SELECT DISTINCT i.id FROM catalog_items i {' '.join(joins)} WHERE {' AND '.join(conditions)}", params

    @staticmethod
    def _album_collapse_scope(query, *, browse_results, eagle_allowed):
        mixed_eagle = (browse_results and eagle_allowed and 'eagle' in query.sources
                       and not (query.media or query.item_type or query.channel)
                       and not query.target.startswith('eagle_folder:'))
        if not query.album_reading and (query.presentation == 'works' or mixed_eagle):
            return replace(query, presentation='', channel='', media='', item_type='album', cursor='')
        return None

    def quick_explore_choices(self, query, field):
        from .quick_explore import count_choices

        key, revision = self._browse_cache_context(query)
        key += f':explore={field}'
        choices = self._browse_cache.get_explore_choices(key, revision)
        if choices is None:
            choices = count_choices(self, query, field)
            self._browse_cache.store_explore_choices(key, revision, choices)
        return choices

    @staticmethod
    def keyword_membership_query(keywords):
        """Union topic searches with one FTS pass and one Chinese text pass.

        Match the Collection search semantics without ranking/snippets or
        repeating a whole-library tag aggregation once per keyword.
        Visibility, mode and other filters are applied by the enclosing set.
        """
        terms = [_fts_query(value) for value in keywords]
        groups = [re.findall(r'[\w\u3400-\u9fff-]+', value.lower())[:24]
                  for value in keywords if re.search(r'[\u3400-\u9fff]', value)]
        params = {'keyword_fts': ' OR '.join('(' + term + ')' for term in terms if term),
                  'keyword_chinese': json.dumps(groups, ensure_ascii=False)}
        fts = 'SELECT catalog_item_id AS id FROM catalog_fts WHERE catalog_fts MATCH :keyword_fts'
        if not groups:
            return fts, params
        return '''WITH topic_text AS MATERIALIZED (
            SELECT a.id,lower(COALESCE(a.title,'') || ' ' || COALESCE(a.description,'') || ' ' ||
                COALESCE((SELECT group_concat(ct.name,' ') FROM catalog_item_tags cit
                    JOIN catalog_tags ct ON ct.id=cit.tag_id WHERE cit.catalog_item_id=a.id),'')) AS body
            FROM catalog_items a)
            ''' + fts + ''' UNION SELECT t.id FROM topic_text t WHERE EXISTS (
                SELECT 1 FROM json_each(:keyword_chinese) phrase WHERE NOT EXISTS (
                    SELECT 1 FROM json_each(phrase.value) word WHERE instr(t.body,word.value)=0))''', params

    def _selection_plan(self, query, candidate_ids=None, *, topic_search=False, browse_results=False):
        params: dict[str, Any] = {"limit": query.limit + 1, "seed": query.seed or 1}
        joins = ["LEFT JOIN item_user_state us ON us.catalog_item_id=i.id"]
        conditions = ["i.is_deleted=0", "COALESCE(us.hidden,0)=0"]
        if query.mode:
            from .modes import ModeService
            modes = ModeService(self.database)
            if candidate_ids is not None:
                mode_expression, mode_params = modes.expression()
                conditions.append(f'({mode_expression})=:active_mode')
                params.update(mode_params, active_mode=query.mode)
            else:
                mode_clause, mode_params = modes.predicate(query.mode)
                conditions.append(mode_clause)
                params.update(mode_params)
        eagle_allowed = self._eagle_allowed()
        conditions.append(self._visibility_sql())
        if query.target:
            condition, target_params = BrowseTargetService(self.database).predicate(
                query.target, sources=query.sources, eagle_allowed=eagle_allowed, archive=query.archive,
                include_albums=query.channel == 'album' and not query.album_reading,
            )
            conditions.append(condition)
            params.update(target_params)
        if candidate_ids is not None:
            placeholders = []
            for index, item_id in enumerate(candidate_ids):
                params[f"candidate_{index}"] = item_id
                placeholders.append(f":candidate_{index}")
            conditions.append(f"i.id IN ({','.join(placeholders)})")
        if query.scope == "gallery":
            conditions.append("EXISTS (SELECT 1 FROM catalog_origins go WHERE go.catalog_item_id=i.id AND go.source_kind IN ('local','eagle','bookmarks') AND go.stale=0)")
        elif query.scope == "resources":
            conditions.append("EXISTS (SELECT 1 FROM catalog_origins ro WHERE ro.catalog_item_id=i.id AND ro.source_kind='resources' AND ro.stale=0)")
        if query.sources:
            placeholders = []
            for index, source in enumerate(query.sources):
                if source == "eagle" and not eagle_allowed:
                    continue
                params[f"source_{index}"] = source
                placeholders.append(f":source_{index}")
            conditions.append(f"EXISTS (SELECT 1 FROM catalog_origins so WHERE so.catalog_item_id=i.id AND so.stale=0 AND so.source_kind IN ({','.join(placeholders)}) AND {origin_archive_sql('so', query.archive)})" if placeholders else "0=1")
        if query.media:
            params["media"] = query.media
            conditions.append(f"({media_category_sql(reviewed=True)})=:media")
        if query.site_domain:
            params['site_domain'] = query.site_domain
            album_ids = [item_id for item_id, domain in self.eagle_album_site_domains(
                query, eagle_allowed=eagle_allowed).items() if domain == query.site_domain]
            site_clause = f'{SITE_DOMAIN_SQL}=:site_domain'
            if album_ids:
                params['site_album_ids'] = json.dumps(album_ids)
                site_clause = f'({site_clause} OR i.id IN (SELECT value FROM json_each(:site_album_ids)))'
            conditions.append(site_clause)
        if query.item_type:
            params["item_type"] = query.item_type
            if query.item_type == "bookmark":
                conditions.append(f"EXISTS (SELECT 1 FROM catalog_origins bo WHERE bo.catalog_item_id=i.id AND bo.source_kind='bookmarks' AND bo.stale=0 AND {origin_archive_sql('bo', query.archive)})")
            else:
                conditions.append("i.item_type=:item_type")
        if query.folder:
            if "bookmarks" not in query.sources:
                conditions.append("0=1")
            params["folder"] = query.folder
            conditions.append(f"""
                EXISTS (
                    SELECT 1 FROM catalog_origins folder_origin
                    WHERE folder_origin.catalog_item_id=i.id
                      AND folder_origin.source_kind='bookmarks' AND folder_origin.stale=0
                      AND {origin_archive_sql('folder_origin', query.archive)}
                      AND json_valid(folder_origin.metadata_json)
                      AND (json_extract(folder_origin.metadata_json,'$.folder_path')=:folder
                           OR substr(json_extract(folder_origin.metadata_json,'$.folder_path'),1,length(:folder)+3)=:folder||' / ')
                )
            """)
        if query.favorite:
            conditions.append("COALESCE(us.favorite,0)=1")
        if query.unviewed:
            conditions.append("COALESCE(us.open_count,0)=0")
        if query.duration_min is not None:
            params["duration_min"] = query.duration_min
            conditions.append("i.duration_seconds>=:duration_min")
        if query.duration_max is not None:
            params["duration_max"] = query.duration_max
            conditions.append("i.duration_seconds<=:duration_max")
        if query.added_from:
            params["added_from"] = query.added_from
            conditions.append("i.captured_at>=:added_from")
        if query.added_to:
            params["added_to"] = query.added_to
            conditions.append("i.captured_at<=:added_to")
        if query.tags:
            from .aliases import AliasMap, normalized
            with self.database.engine.connect() as conn:
                aliases=AliasMap(conn)
            groups={normalized(aliases.canonical('tag',tag)):aliases.variants('tag',tag) for tag in query.tags}
            choices=list(groups.values()) if query.tag_mode=='all' else [list({v for group in groups.values() for v in group})]
            for index,values in enumerate(choices):
                params[f'tag_group_{index}']=json.dumps(values)
                conditions.append(f'''i.id IN (SELECT cit.catalog_item_id FROM catalog_tags ct
                    JOIN catalog_item_tags cit ON cit.tag_id=ct.id
                    WHERE ct.normalized_name IN (SELECT value FROM json_each(:tag_group_{index})))''')
        if query.attribute:
            from .classification import filter_sql
            # An indexed superset narrows the expensive effective-value checks.
            # Direct values plus immediate parents/children include every common
            # or inherited match; filter_sql remains the final authority.
            from .aliases import AliasMap, normalized, person_sql
            with self.database.engine.connect() as conn:
                aliases=AliasMap(conn)
            params['attribute_candidates'] = json.dumps([
                v.split('=',1)[0]+'='+normalized(aliases.canonical('people',v.split('=',1)[1]))
                    if v.split('=',1)[0] in {'people','author','artist'} and aliases.known('people',v.split('=',1)[1]) else v
                for v in query.attribute])
            conditions.append(f'''i.id IN (WITH attribute_candidates AS MATERIALIZED (
                SELECT DISTINCT v.catalog_item_id FROM catalog_field_values v,json_each(v.values_json) j
                WHERE v.field_key IN (SELECT substr(value,1,instr(value,'=')-1) FROM json_each(:attribute_candidates))
                AND (CASE WHEN v.field_key IN ('people','author','artist') THEN v.field_key || '=' || {person_sql('j.value')}
                    ELSE v.field_key || '=' || j.value END) IN (SELECT value FROM json_each(:attribute_candidates)))
                SELECT catalog_item_id FROM attribute_candidates
                UNION SELECT am.album_id FROM catalog_album_members am JOIN attribute_candidates ac ON ac.catalog_item_id=am.member_id
                UNION SELECT am.member_id FROM catalog_album_members am JOIN attribute_candidates ac ON ac.catalog_item_id=am.album_id)''')
            clause, bindings = filter_sql(query.attribute, query.attribute_scope, query.country_mode)
            conditions.append(clause)
            params.update(bindings)
        parent_query = self._album_collapse_scope(query, browse_results=browse_results, eagle_allowed=eagle_allowed)
        if parent_query is not None:
            # Find matching albums before pagination. Works tabs also suppress
            # pages when the matching album belongs to another tab.
            parent_sql, parent_params = self.membership_query(parent_query, topic_search=topic_search)
            parent_sql = re.sub(r':([a-zA-Z_]\w*)', lambda match: ':works_' + match[1], parent_sql)
            params.update({'works_' + key: value for key, value in parent_params.items()})
            conditions.append('''i.id NOT IN (WITH work_scope AS MATERIALIZED (''' + parent_sql + ''')
                SELECT am.member_id FROM work_scope ws JOIN catalog_album_members am ON am.album_id=ws.id)''')
        rank_expression = "0.0"
        match_select = """
            NULL AS fts_matched_title,
            NULL AS fts_matched_description,
            NULL AS fts_matched_tags,
            NULL AS fts_matched_content,
        """
        search_prefix = ""
        fts = _fts_query(query.q)
        album_search = query.channel == 'album' and not query.album_reading
        metadata_search = query.channel == 'video' or album_search
        if query.q and not (fts or metadata_search):
            conditions.append("0=1")
        if query.q and (fts or metadata_search):
            from .aliases import AliasMap, normalized
            with self.database.engine.connect() as conn:
                aliases=AliasMap(conn)
            alias_kinds = [kind for kind in ('tag', 'people') if aliases.known(kind, query.q)]
            extra_matches = []
            if alias_kinds:
                variants={v for kind in alias_kinds for v in aliases.variants(kind,query.q)}
                fts=' OR '.join('('+_fts_query(v)+')' for v in sorted(variants) if _fts_query(v))
            if metadata_search or 'tag' in alias_kinds:
                params['search_tags'] = json.dumps(aliases.variants('tag', query.q))
                extra_matches.append('''SELECT it.catalog_item_id FROM catalog_tags t
                    JOIN catalog_item_tags it ON it.tag_id=t.id
                    WHERE t.normalized_name IN (SELECT value FROM json_each(:search_tags))''')
            if 'people' in alias_kinds:
                from .classification import filter_sql
                from .aliases import PEOPLE_FIELDS
                for field in PEOPLE_FIELDS:
                    clause, bindings = filter_sql([field + '=' + query.q])
                    for key in sorted(bindings, key=len, reverse=True):
                        name = 'search_alias_' + field + '_' + key
                        clause = clause.replace(':' + key, ':' + name)
                        params[name] = bindings[key]
                    extra_matches.append('SELECT i.id FROM catalog_items i WHERE ' + clause)
                params['search_alias_people'] = json.dumps(aliases.variants('people', query.q))
                extra_matches.append('''SELECT ip.catalog_item_id FROM item_people ip JOIN people p ON p.id=ip.person_id
                    WHERE flowinone_label(p.display_name) IN (SELECT value FROM json_each(:search_alias_people))''')
            if metadata_search:
                params['search_metadata'] = normalized(query.q)
                # Imported classifications live separately from the FTS document.
                extra_matches.append('''SELECT v.catalog_item_id FROM catalog_field_values v, json_each(v.values_json) j
                    WHERE v.field_key IN ('people', 'topics') AND j.type='text'
                    AND flowinone_label(j.value)=:search_metadata
                    AND (v.source='user' OR NOT EXISTS(SELECT 1 FROM catalog_field_values u
                        WHERE u.catalog_item_id=v.catalog_item_id AND u.field_key=v.field_key AND u.source='user'))''')
            if album_search:
                from .classification import filter_sql
                # Check matching member values against the same effective-field
                # rules used by album details and filters.
                for field in ('people', 'topics'):
                    bind = f'search_common_{field}'
                    predicate, _ = filter_sql((), choice=(field, 'candidate.value'), item='candidate.album_id')
                    predicate = predicate.replace(':classification_choice_key', ':' + bind)
                    params[bind] = field
                    extra_matches.append(f'''SELECT candidate.album_id FROM (
                        SELECT DISTINCT m.album_id, j.value FROM catalog_field_values v
                        JOIN catalog_album_members m ON m.member_id=v.catalog_item_id
                        JOIN json_each(v.values_json) j
                        WHERE v.field_key=:{bind} AND j.type='text' AND flowinone_label(j.value)=:search_metadata
                    ) candidate WHERE {predicate}''')
            params["fts"] = fts or '""'
            words = _search_terms(query.q.lower()) if re.search(r'[\u3400-\u9fff]', query.q) else []
            substring_cte = ''
            title_fallback = "''"
            if words:
                # unicode61 treats uninterrupted Chinese as one token. Keep
                # album substring matching, and allow topic resources to find
                # Chinese phrases inside longer titles/descriptions/tags.
                title_conditions = []
                broad_substring = topic_search or query.target.startswith('collection:')
                searchable = ("COALESCE(a.title,'') || ' ' || COALESCE(a.description,'') || ' ' || "
                              "COALESCE((SELECT group_concat(ct.name,' ') FROM catalog_item_tags cit "
                              "JOIN catalog_tags ct ON ct.id=cit.tag_id WHERE cit.catalog_item_id=a.id),'')"
                              if broad_substring else "a.title")
                for number, word in enumerate(words):
                    params[f"album_word_{number}"] = word
                    title_conditions.append(f"instr(lower({searchable}),:album_word_{number})>0")
                if not broad_substring:
                    title_conditions.append("a.item_type='album'")
                substring_cte = ("substring_matches AS MATERIALIZED (SELECT a.id FROM catalog_items a WHERE "
                                 + " AND ".join(title_conditions) + "), ")
                extra_matches.append("SELECT id FROM substring_matches")
                if not alias_kinds:
                    title_fallback = "CASE WHEN i.id IN (SELECT id FROM substring_matches) THEN char(1)||i.title||char(2) END"
            if extra_matches:
                search_prefix = """
                    WITH search_matches AS MATERIALIZED (
                        SELECT catalog_item_id,bm25(catalog_fts) AS rank,
                               highlight(catalog_fts,1,char(1),char(2)) AS title_match,
                               highlight(catalog_fts,2,char(1),char(2)) AS description_match,
                               highlight(catalog_fts,3,char(1),char(2)) AS tags_match,
                               snippet(catalog_fts,4,char(1),char(2),'…',20) AS content_match
                        FROM catalog_fts WHERE catalog_fts MATCH :fts
                    ), """ + substring_cte + """search_ids AS (
                        SELECT catalog_item_id FROM search_matches
                        UNION """ + " UNION ".join(extra_matches) + ") "
                joins.extend([
                    "JOIN search_ids si ON si.catalog_item_id=i.id",
                    "LEFT JOIN search_matches sm ON sm.catalog_item_id=i.id",
                ])
                params["album_exact"] = query.q.lower()
                rank_expression = "CASE WHEN i.item_type='album' AND lower(i.title)=:album_exact THEN -1000000 ELSE COALESCE(sm.rank,0) END"
                match_select = f"""
                    COALESCE(sm.title_match,{title_fallback}) AS fts_matched_title,
                    sm.description_match AS fts_matched_description,
                    sm.tags_match AS fts_matched_tags,sm.content_match AS fts_matched_content,
                """
            else:
                joins.append("JOIN catalog_fts f ON f.catalog_item_id=i.id")
                conditions.append("catalog_fts MATCH :fts")
                rank_expression = "bm25(catalog_fts)"
                match_select = """
                    highlight(catalog_fts, 1, char(1), char(2)) AS fts_matched_title,
                    highlight(catalog_fts, 2, char(1), char(2)) AS fts_matched_description,
                    highlight(catalog_fts, 3, char(1), char(2)) AS fts_matched_tags,
                    snippet(catalog_fts, 4, char(1), char(2), '…', 20) AS fts_matched_content,
                """

        return joins, conditions, params, rank_expression, match_select, search_prefix, eagle_allowed

    @staticmethod
    def _ordering(query, rank_expression, params, profile=None, eagle_allowed=True):
        secondary_expression = None

        if query.sort == "page_order":
            sort_expression, direction = "flowinone_natural_key(i.title)", "ASC"
        elif query.sort == "title":
            sort_expression, direction = "lower(i.title)", "ASC"
        elif query.sort == "random":
            # Deterministic and seed-sensitive; changing the seed changes the
            # coefficients instead of adding the same constant to every row.
            sort_expression, direction = (
                "((unicode(substr(i.id,1,1))*(1103515245+(:seed%997)*97) + "
                "unicode(substr(i.id,5,1))*(12345+(:seed%991)*193) + "
                "unicode(substr(i.id,9,1))*2654435761 + "
                "unicode(substr(i.id,13,1))*(:seed+104729)) & 2147483647)",
                "ASC",
            )
        elif query.sort == 'personalized' and profile.count:
            from .preferences import score_plan
            sort_expression, preference_params = score_plan(profile)
            params.update(preference_params)
            direction = 'DESC'
            secondary_expression = "COALESCE(i.captured_at,i.indexed_at)"
        elif query.sort == "relevance" and query.q:
            sort_expression, direction = rank_expression, "ASC"
        elif query.sort == "most_viewed":
            sort_expression, direction = "COALESCE(us.open_count,0)", "DESC"
        elif query.sort == "website_views":
            from .web_metrics import sort_expression as website_sort
            sort_expression, direction = website_sort(query, eagle_allowed), "DESC"
        elif query.sort == "recently_viewed":
            sort_expression, direction = "COALESCE(us.last_viewed_at,'')", "DESC"
        elif query.sort == "favorites":
            sort_expression, direction = "COALESCE(us.favorite,0)", "DESC"
        else:
            sort_expression, direction = "COALESCE(i.captured_at,i.indexed_at)", "DESC"
        if query.reverse:
            direction = "DESC" if direction == "ASC" else "ASC"
        id_direction = "DESC" if query.reverse else "ASC"
        return sort_expression, direction, secondary_expression, id_direction

    def list(
        self,
        query: CatalogQuery,
        *,
        candidate_ids: tuple[str, ...] | None = None,
        include_facets: bool = True,
        include_items: bool = True,
    ) -> dict[str, Any]:
        """Read a page, or only its cached exact total for topic chips."""
        profile = None
        if query.sort == 'personalized':
            from dataclasses import replace
            from .preferences import load_profile
            query = replace(query, mode=query.mode or 'non-h')
            with self.database.engine.connect() as conn:
                profile = load_profile(conn, query.mode)
        if candidate_ids is not None and not candidate_ids:
            return {"items": [], "next_cursor": None, "total_estimate": 0, "query": query.public_dict(), "preference_profile": profile.public() if profile else None, "facets": self.facets(query) if include_facets else {}}
        cursor = self._decode_cursor(query)
        if profile and cursor and cursor.get('preference_revision') != profile.revision:
            from .preferences import PreferenceChanged
            raise PreferenceChanged('偏好已更新，請從第一批重新瀏覽。')
        joins, conditions, params, rank_expression, match_select, search_prefix, eagle_allowed = self._selection_plan(
            query, candidate_ids, browse_results=candidate_ids is None,
        )
        sort_expression, direction, secondary_expression, id_direction = self._ordering(query, rank_expression, params, profile, eagle_allowed)
        filter_conditions = conditions
        page_conditions = conditions.copy()
        if cursor:
            params["cursor_sort"] = cursor.get("sort")
            params["cursor_id"] = cursor.get("id")
            comparator = ">" if direction == "ASC" else "<"
            id_comparator = "<" if query.reverse else ">"
            tie_condition = f'i.id{id_comparator}:cursor_id'
            if secondary_expression:
                params['cursor_added'] = cursor.get('preference_added')
                tie_condition = f'(({secondary_expression}) {comparator} :cursor_added OR (({secondary_expression})=:cursor_added AND {tie_condition}))'
            page_conditions.append(f"(({sort_expression}) {comparator} :cursor_sort OR (({sort_expression})=:cursor_sort AND {tie_condition}))")

        eagle_clause = "" if eagle_allowed else "AND o.source_kind!='eagle'"
        secondary_select = f'{secondary_expression} AS preference_added,' if secondary_expression else ''
        secondary_order = f'preference_added {direction},' if secondary_expression else ''
        sql = f"""{search_prefix}
            SELECT i.*, COALESCE(us.favorite,0) AS favorite, COALESCE(us.hidden,0) AS hidden,
                   {media_override_sql()} AS media_category_override,
                   COALESCE(us.open_count,0) AS open_count, us.last_viewed_at,
                   ({sort_expression}) AS sort_value,
                   {secondary_select}
                   {match_select}
                   (SELECT GROUP_CONCAT(name, char(31)) FROM (SELECT DISTINCT t.name AS name FROM catalog_tags t JOIN catalog_item_tags it ON it.tag_id=t.id WHERE it.catalog_item_id=i.id ORDER BY t.name)) AS tag_names,
                   (SELECT GROUP_CONCAT(DISTINCT source_kind) FROM catalog_origins o WHERE o.catalog_item_id=i.id AND o.stale=0 {eagle_clause} AND {origin_archive_sql('o', query.archive)}) AS source_names
            FROM catalog_items i {' '.join(joins)}
            WHERE {' AND '.join(page_conditions)}
            ORDER BY sort_value {direction}, {secondary_order} i.id {id_direction} LIMIT :limit
        """
        cache_context = self._browse_cache_context(query) if candidate_ids is None else None
        with self.database.engine.connect() as conn:
            rows = list(conn.execute(text(sql), params).mappings()) if include_items else []
            total = self._browse_cache.get_total(*cache_context) if cache_context else None
            if total is None:
                count_sql = f"{search_prefix} SELECT COUNT(DISTINCT i.id) FROM catalog_items i {' '.join(joins)} WHERE {' AND '.join(filter_conditions)}"
                count_params = {key: value for key, value in params.items() if key not in {"limit", "cursor_sort", "cursor_id"}}
                total = int(conn.execute(text(count_sql), count_params).scalar() or 0)
                if cache_context:
                    self._browse_cache.store_total(*cache_context, total)
        has_more = len(rows) > query.limit
        rows = rows[: query.limit]
        preference_cursor = {'preference_revision': profile.revision} if profile else {}
        if secondary_expression and rows:
            preference_cursor['preference_added'] = rows[-1]['preference_added']
        next_cursor = self._encode_cursor(query, rows[-1]["sort_value"], rows[-1]["id"], **preference_cursor) if has_more and rows else None
        from .classification import decorate_items
        with self.database.engine.connect() as conn:
            items = [self._row(row) for row in rows]
            from .preferences import features, decorate_feedback
            item_features = {item['id']: features(item['title'], item['tags']) for item in items} if profile else None
            items = decorate_items(conn, items)
            decorate_feedback(conn, items, query.mode, profile=profile, item_features=item_features)
            if query.sort == 'website_views':
                from .web_metrics import decorate_metrics
                decorate_metrics(conn, items, query, eagle_allowed)
                coverage = int(conn.execute(text(f"{search_prefix} SELECT COUNT(DISTINCT i.id) FROM catalog_items i {' '.join(joins)} WHERE {' AND '.join(filter_conditions)} AND ({sort_expression})>=0"), params).scalar() or 0)
            else:
                coverage = None
        return {"items": items, "next_cursor": next_cursor, "total_estimate": total, "query": query.public_dict(), "website_metrics_known": coverage, "preference_profile": profile.public() if profile else None, "facets": self.facets(query, cache_context=cache_context) if include_facets else {}}

    def image_sequence(self, query: CatalogQuery) -> list[str]:
        """Snapshot image order with the exact browse membership and ordering plan."""
        if 'eagle' not in query.sources or not self._eagle_allowed():
            return []
        joins, conditions, params, rank, match_select, prefix, _ = self._selection_plan(query, browse_results=True)
        conditions.append("i.item_type='image'")
        conditions.append("EXISTS (SELECT 1 FROM catalog_origins eo WHERE eo.catalog_item_id=i.id AND eo.source_kind='eagle' AND eo.stale=0)")
        profile = None
        if query.sort == 'personalized':
            from .preferences import load_profile
            with self.database.engine.connect() as conn:
                profile = load_profile(conn, query.mode or 'non-h')
        order, direction, secondary, id_direction = self._ordering(query, rank, params, profile)
        secondary_order = f', ({secondary}) {direction}' if secondary else ''
        sql = f"""{prefix} SELECT i.id, i.item_type, {match_select} i.title FROM catalog_items i {' '.join(joins)}
            WHERE {' AND '.join(conditions)}
            ORDER BY ({order}) {direction}{secondary_order}, i.id {id_direction}"""
        with self.database.engine.connect() as conn:
            rows = [self._row(row) for row in conn.execute(text(sql), params).mappings()]
        # Match the source chosen by the card presenter, including merged items.
        result = []
        for start in range(0, len(rows), 400):
            chunk = rows[start:start + 400]
            bindings = {f'item_{index}': row['id'] for index, row in enumerate(chunk)}
            placeholders = ','.join(':' + key for key in bindings)
            origins = {}
            with self.database.engine.connect() as conn:
                for item_id, source in conn.execute(text(f"SELECT DISTINCT catalog_item_id, source_kind FROM catalog_origins o WHERE catalog_item_id IN ({placeholders}) AND stale=0 AND {origin_archive_sql('o', query.archive)}"), bindings):
                    origins.setdefault(item_id, set()).add(source)
            for row in chunk:
                sources = list(query.sources)
                if query.q and row.get('match_reason', {}).get('field') == 'content' and 'resources' in sources:
                    sources.remove('resources')
                    sources.insert(0, 'resources')
                chosen = next((source for source in sources if source in origins.get(row['id'], {})), None)
                if chosen == 'eagle':
                    result.append(row['id'])
        return result

    def matching_ids(self, query: CatalogQuery, candidate_ids: list[str]) -> set[str]:
        """Apply the same Navigator filters to a bounded related-item pool."""
        matches: set[str] = set()
        unique_ids = list(dict.fromkeys(candidate_ids))
        for start in range(0, len(unique_ids), 100):
            chunk = tuple(unique_ids[start:start + 100])
            values = query.public_dict()
            values.update({"limit": len(chunk), "cursor": None})
            page = self.list(CatalogQuery.create(**values), candidate_ids=chunk, include_facets=False)
            matches.update(item["id"] for item in page["items"])
        return matches

    def facets(
        self,
        query: CatalogQuery,
        *,
        cache_context: tuple[str, str] | None = None,
    ) -> dict[str, Any]:
        """Return catalog facets with live sync state kept outside the cache."""
        cache_key, cache_revision = cache_context or self._browse_cache_context(query)
        origin_visibility = "1=1" if self._eagle_allowed() else "source_kind!='eagle'"
        archive_clause = origin_archive_sql('catalog_origins', query.archive)
        visibility = (self._visibility_sql() + " AND EXISTS (SELECT 1 FROM catalog_origins "
                      "WHERE catalog_item_id=i.id AND stale=0 AND " + origin_visibility + " AND " + archive_clause + ")")
        mode_clause, mode_params = '1=1', {}
        if query.mode:
            from .modes import ModeService
            mode_clause, mode_params = ModeService(self.database).predicate(query.mode)
            visibility += f' AND {mode_clause}'
        if query.channel:
            # A channel's discovery metadata belongs to that content world.
            # Ordinary Navigator facets retain their existing semantics.
            facet_query = CatalogQuery.create(channel=query.channel, mode=query.mode,
                                              sources=query.sources, archive=query.archive,
                                              album_reading=query.album_reading,
                                              target=query.target if query.album_reading else '')
            joins, conditions, bindings, *_ = self._selection_plan(facet_query)
            selected = 'SELECT i.id FROM catalog_items i ' + ' '.join(joins) + ' WHERE ' + ' AND '.join(conditions)
            mode_clause = f'i.id IN ({selected})'
            mode_params = bindings
            visibility += f' AND {mode_clause}'
        cached = self._browse_cache.get_facets(cache_key, cache_revision)
        if cached is None:
            with self.database.engine.connect() as conn:
                sources = tuple(
                    (str(source), int(count))
                    for source, count in conn.execute(
                        text(
                            "SELECT source_kind,COUNT(DISTINCT catalog_item_id) "
                            f"FROM catalog_origins WHERE stale=0 AND {origin_visibility} AND {archive_clause} "
                            f"AND catalog_item_id IN (SELECT i.id FROM catalog_items i WHERE {mode_clause}) GROUP BY source_kind"
                        ), mode_params
                    ).all()
                )
                types = tuple(
                    (str(item_type), int(count))
                    for item_type, count in conn.execute(
                        text(
                            "SELECT item_type,COUNT(*) FROM catalog_items i "
                            f"WHERE is_deleted=0 AND {visibility} GROUP BY item_type"
                        ), mode_params
                    ).all()
                )
                from .aliases import tag_display_sql
                tags = tuple(
                    (str(row["name"]), int(row["count"]))
                    for row in conn.execute(
                        text(
                            f"SELECT {tag_display_sql('t.name')} AS name,COUNT(DISTINCT it.catalog_item_id) AS count "
                            "FROM catalog_tags t JOIN catalog_item_tags it ON it.tag_id=t.id "
                            f"JOIN catalog_items i ON i.id=it.catalog_item_id WHERE {visibility} "
                            "GROUP BY 1 ORDER BY count DESC,1 LIMIT 100"
                        ), mode_params
                    ).mappings()
                )
            cached = _CachedFacets(sources=sources, types=types, tags=tags)
            self._browse_cache.store_facets(cache_key, cache_revision, cached)
        return {**cached.as_dict(), "sync": self.sync_status()}

    def sync_status(self) -> dict[str, dict[str, Any]]:
        """Merge durable results with lock-safe, process-local live progress."""
        try:
            with self.database.engine.connect() as conn:
                sync = {}
                for row in conn.execute(
                    text(
                        "SELECT source_kind,status,item_count,error_message,synced_at,"
                        "cursor_version,cursor_json FROM catalog_sync_state"
                    )
                ).mappings():
                    state = {
                        "status": row["status"],
                        "item_count": row["item_count"],
                        "error": row["error_message"],
                        "synced_at": row["synced_at"],
                    }
                    if (
                        row["source_kind"] == "eagle"
                        and int(row["cursor_version"] or 0) == EAGLE_SYNC_CURSOR_VERSION
                        and row["cursor_json"]
                    ):
                        cursor = _json(row["cursor_json"], {})
                        if isinstance(cursor, dict):
                            state.update(
                                {
                                    "processed": int(cursor.get("next_offset") or 0),
                                    "total": cursor.get("total"),
                                    "changed": int(cursor.get("changed") or 0),
                                    "skipped": int(cursor.get("skipped") or 0),
                                    "resumed": int(cursor.get("next_offset") or 0) > 0,
                                    "full_rescan": cursor.get("mode") == "full",
                                }
                            )
                    sync[row["source_kind"]] = state
        except Exception as exc:
            if not database_is_locked(exc):
                raise
            sync = {}
        for source, runtime_state in self.database.catalog_sync_status().items():
            durable_state = sync.get(source, {})
            runtime_is_active = runtime_state.get("status") in {"syncing", "retrying"}
            runtime_is_current = str(runtime_state.get("synced_at") or "") >= str(
                durable_state.get("synced_at") or ""
            )
            if runtime_is_active or runtime_is_current:
                sync[source] = {
                    **durable_state,
                    **runtime_state,
                }
        return sync

    def get(self, item_id: str) -> dict[str, Any]:
        visibility = self._visibility_sql()
        eagle_clause = "" if self._eagle_allowed() else "AND source_kind!='eagle'"
        with self.database.engine.connect() as conn:
            row = conn.execute(
                text(f"SELECT i.*,{media_override_sql()} media_category_override,COALESCE(us.favorite,0) favorite,COALESCE(us.hidden,0) hidden,COALESCE(us.open_count,0) open_count,us.last_viewed_at,'' tag_names,'' source_names FROM catalog_items i LEFT JOIN item_user_state us ON us.catalog_item_id=i.id WHERE i.id=:id AND i.is_deleted=0 AND {visibility}"),
                {"id": item_id},
            ).mappings().first()
            if row is None:
                raise LookupError(item_id)
            result = self._row(row)
            result["origins"] = [dict(origin) for origin in conn.execute(text(f"SELECT source_kind,source_key,detail_uri,original_url,metadata_json,stale FROM catalog_origins WHERE catalog_item_id=:id {eagle_clause}"), {"id": item_id}).mappings()]
            result["tags"] = list(conn.execute(text("SELECT DISTINCT t.name FROM catalog_tags t JOIN catalog_item_tags it ON it.tag_id=t.id WHERE it.catalog_item_id=:id ORDER BY t.name"), {"id": item_id}).scalars())
            from .classification import decorate_items
            decorate_items(conn, [result])
            return result

    def text_excerpts_for_items(self, item_ids: list[str], *, length: int = 440) -> dict[str, str]:
        """Read short extracted-text previews for the current Catalog page."""
        if not item_ids:
            return {}
        with self.database.engine.connect() as conn:
            return CatalogSearchIndex(conn).excerpts(item_ids, length=length)

    def get_origin(self, item_id: str, source_kind: str, *, include_stale: bool = False) -> dict[str, Any] | None:
        """Return the source-owned launch metadata for one canonical item.

        A canonical Catalog item can have several origins. Callers that render a
        source-specific surface must use this method instead of the item-level
        primary URI, otherwise a Bookmark can accidentally open its Resource
        detail page.
        """
        if source_kind == "eagle" and not self._eagle_allowed():
            return None
        stale_clause = "" if include_stale else "AND stale=0"
        with self.database.engine.connect() as conn:
            row = conn.execute(
                text(f"SELECT * FROM catalog_origins WHERE catalog_item_id=:item AND source_kind=:source {stale_clause} ORDER BY last_seen_at DESC LIMIT 1"),
                {"item": item_id, "source": source_kind},
            ).mappings().first()
        if row is None:
            return None
        result = dict(row)
        result["metadata"] = _json(result.pop("metadata_json", "{}"), {})
        result["stale"] = bool(result.get("stale"))
        return result

    def get_origins_for_items(
        self, item_ids: Iterable[str], *, include_stale: bool = False, folder: str = "", archive: str = "active"
    ) -> dict[str, dict[str, dict[str, Any]]]:
        """Load the newest origin for every item/source pair in one query."""
        selected = tuple(dict.fromkeys(str(item_id) for item_id in item_ids if item_id))
        if not selected:
            return {}
        placeholders = ",".join(f":item_{index}" for index in range(len(selected)))
        stale_clause = "" if include_stale else "AND stale=0"
        folder_order = ""
        params = {f"item_{index}": item_id for index, item_id in enumerate(selected)}
        if folder:
            folder_order = (
                "CASE WHEN source_kind='bookmarks' AND json_valid(metadata_json) AND "
                "(json_extract(metadata_json,'$.folder_path')=:folder OR "
                "substr(json_extract(metadata_json,'$.folder_path'),1,length(:folder)+3)=:folder||' / ') "
                "THEN 0 ELSE 1 END, "
            )
            params["folder"] = folder
        eagle_clause = "AND source_kind!='eagle'" if not self._eagle_allowed() else ""
        statement = text(
            "SELECT catalog_origins.*, EXISTS (SELECT 1 FROM catalog_bookmark_archives ba "
            "JOIN catalog_origins bo ON bo.catalog_item_id=ba.catalog_item_id "
            "WHERE ba.catalog_item_id=catalog_origins.catalog_item_id AND bo.source_kind='bookmarks' AND bo.stale=0) AS bookmark_archived "
            f"FROM catalog_origins WHERE catalog_item_id IN ({placeholders}) "
            f"{stale_clause} {eagle_clause} AND {origin_archive_sql('catalog_origins', archive)} "
            f"ORDER BY catalog_item_id, source_kind, {folder_order}last_seen_at DESC"
        )
        with self.database.engine.connect() as conn:
            rows = conn.execute(statement, params).mappings()
            grouped: dict[str, dict[str, dict[str, Any]]] = {}
            for row in rows:
                item_id = str(row["catalog_item_id"])
                source = str(row["source_kind"])
                item_origins = grouped.setdefault(item_id, {})
                if source in item_origins:
                    continue
                result = dict(row)
                result["metadata"] = _json(result.pop("metadata_json", "{}"), {})
                result["stale"] = bool(result.get("stale"))
                item_origins[source] = result
        return grouped

    def record_event(self, item_id: str, event_type: str, *, value: float | None = None, session_id: str | None = None, metadata: dict[str, Any] | None = None) -> dict[str, Any]:
        if event_type not in {"open", "view", "favorite", "unfavorite", "hide", "unhide"}:
            raise ValueError("不支援的 Catalog event")
        if not self._eagle_allowed():
            self.get(item_id)
        now = utc_now_text()
        with user_state_transaction(self.database) as conn:
            if conn.execute(text("SELECT 1 FROM catalog_items WHERE id=:id"), {"id": item_id}).first() is None:
                raise LookupError(item_id)
            write_user_action(conn, item_id, event_type, now=now, value=value,
                              session_id=session_id, metadata=metadata)
        return self.get(item_id)

    def save_session(self, payload: dict[str, Any], session_id: str | None = None) -> dict[str, Any]:
        query = CatalogQuery.create(**(payload.get("query") or {}))
        now = utc_now_text()
        session_id = session_id or new_id()
        focused = str(payload.get("focused_item_id") or "").strip() or None
        with self.database.write_transaction() as conn:
            conn.execute(
                text(
                    """
                    INSERT INTO browse_sessions(id,query_json,query_signature,focused_item_id,cursor,scroll_position,status,created_at,updated_at)
                    VALUES(:id,:query,:signature,:focused,:cursor,:scroll,:status,:now,:now)
                    ON CONFLICT(id) DO UPDATE SET query_json=:query,query_signature=:signature,
                        focused_item_id=:focused,cursor=:cursor,scroll_position=:scroll,status=:status,updated_at=:now
                    """
                ),
                {"id": session_id, "query": json.dumps(query.public_dict(), ensure_ascii=False), "signature": query.signature(), "focused": focused, "cursor": str(payload.get("cursor") or "") or None, "scroll": max(0, int(payload.get("scroll_position") or 0)), "status": str(payload.get("status") or "active"), "now": now},
            )
        return self.get_session(session_id)

    def get_session(self, session_id: str) -> dict[str, Any]:
        with self.database.engine.connect() as conn:
            row = conn.execute(text("SELECT * FROM browse_sessions WHERE id=:id"), {"id": session_id}).mappings().first()
        if row is None:
            raise LookupError(session_id)
        result = dict(row)
        result["query"] = _json(result.pop("query_json"), {})
        return result

    def recent_sessions(self, limit: int = 3) -> list[dict[str, Any]]:
        with self.database.engine.connect() as conn:
            rows = list(conn.execute(text("SELECT * FROM browse_sessions WHERE status='active' ORDER BY updated_at DESC LIMIT :limit"), {"limit": max(1, min(limit, 20))}).mappings())
        output = []
        for row in rows:
            result = dict(row)
            result["query"] = _json(result.pop("query_json"), {})
            output.append(result)
        return output

    @staticmethod
    def _saved_search_result(row: dict[str, Any]) -> dict[str, Any]:
        """Normalize a persisted saved search before exposing it to callers."""
        result = dict(row)
        query = CatalogQuery.create(**_json(result.pop("query_json"), {}))
        result["query"] = query.public_dict()
        result["pinned"] = bool(result.pop("is_pinned"))
        return result

    def save_search(
        self,
        label: str,
        query: dict[str, Any],
        *,
        saved_search_id: str | None = None,
        pinned: bool = True,
    ) -> dict[str, Any]:
        """Create or update a named, reusable Navigator query.

        Browse sessions intentionally remain ephemeral and are updated while a
        user scrolls.  A saved search has its own record so a later session
        update can never overwrite the name or pinned state a user chose.
        """
        normalized_label = " ".join(str(label or "").split())[:80]
        if not normalized_label:
            raise ValueError("儲存搜尋需要名稱")
        normalized = CatalogQuery.create(**(query or {}))
        normalized_query = normalized.public_dict()
        normalized_query["cursor"] = None
        now = utc_now_text()
        search_id = saved_search_id or new_id()
        stored_query = json.dumps(normalized_query, ensure_ascii=False)
        signature = normalized.signature()
        with self.database.write_transaction() as conn:
            conn.execute(text("""
                INSERT INTO saved_catalog_searches(
                    id,label,query_json,query_signature,is_pinned,created_at,updated_at,last_used_at
                ) VALUES(:id,:label,:query,:signature,:pinned,:now,:now,NULL)
                ON CONFLICT(id) DO UPDATE SET label=excluded.label, query_json=excluded.query_json,
                    query_signature=excluded.query_signature, is_pinned=excluded.is_pinned,
                    updated_at=excluded.updated_at
            """), {"id": search_id, "label": normalized_label, "query": stored_query,
                   "signature": signature, "pinned": int(bool(pinned)), "now": now})
        return self.get_saved_search(search_id)

    def get_saved_search(self, saved_search_id: str) -> dict[str, Any]:
        with self.database.engine.connect() as conn:
            row = conn.execute(
                text("SELECT * FROM saved_catalog_searches WHERE id=:id"),
                {"id": saved_search_id},
            ).mappings().first()
        if row is None:
            raise LookupError(saved_search_id)
        return self._saved_search_result(dict(row))

    def list_saved_searches(self, limit: int = 12) -> list[dict[str, Any]]:
        with self.database.engine.connect() as conn:
            rows = list(
                conn.execute(
                    text(
                        """
                        SELECT * FROM saved_catalog_searches
                        ORDER BY is_pinned DESC, updated_at DESC
                        LIMIT :limit
                        """
                    ),
                    {"limit": max(1, min(int(limit), 50))},
                ).mappings()
            )
        return [self._saved_search_result(dict(row)) for row in rows]

    def delete_saved_search(self, saved_search_id: str) -> None:
        with self.database.write_transaction() as conn:
            result = conn.execute(
                text("DELETE FROM saved_catalog_searches WHERE id=:id"),
                {"id": saved_search_id},
            )
        if not result.rowcount:
            raise LookupError(saved_search_id)
