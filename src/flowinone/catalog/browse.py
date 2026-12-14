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
from . import home_cache
from .locking import database_is_locked
from .media import media_category_sql
from .site_domains import EAGLE_ALBUM_SITE_DOMAINS_SQL, SITE_DOMAIN_SQL
from .user_state import write_user_action, user_state_transaction
from .query import CATALOG_SOURCES, CatalogQuery, _json
from .search import MATCH_NAMES, compile_search
from .targets import BrowseTargetService
from .bookmark_archive import origin_archive_sql

CATALOG_BROWSE_CACHE_MAX_ENTRIES = 128
CATALOG_BROWSE_CACHE_COMPONENT = "catalog_browse_cache"
NAVIGATOR_PAGE_MAX = 100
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
        self._entries: OrderedDict[tuple[str, str], _BrowseCacheEntry] = OrderedDict()
        self._album_domains: tuple[str, dict[str, str]] | None = None
        self._bookmark_indexes = {}
        self._lock = RLock()

    def _entry(self, key: tuple[str, str]) -> _BrowseCacheEntry:
        entry = self._entries.pop(key, None)
        if entry is None:
            entry = _BrowseCacheEntry()
        self._entries[key] = entry
        while len(self._entries) > self.max_entries:
            self._entries.popitem(last=False)
        return entry

    def get_total(self, key: str, revision: str) -> int | None:
        with self._lock:
            key = (key, revision)
            entry = self._entries.get(key)
            if entry is None:
                return None
            self._entries.move_to_end(key)
            return entry.total

    def store_total(self, key: str, revision: str, total: int) -> None:
        with self._lock:
            self._entry((key, revision)).total = total

    def get_facets(self, key: str, revision: str) -> _CachedFacets | None:
        with self._lock:
            key = (key, revision)
            entry = self._entries.get(key)
            if entry is None:
                return None
            self._entries.move_to_end(key)
            return entry.facets

    def store_facets(self, key: str, revision: str, facets: _CachedFacets) -> None:
        with self._lock:
            self._entry((key, revision)).facets = facets

    def get_explore_choices(self, key, revision):
        with self._lock:
            key = (key, revision)
            entry = self._entries.get(key)
            if entry is not None:
                self._entries.move_to_end(key)
                return entry.explore_choices
        return None

    def store_explore_choices(self, key, revision, choices):
        with self._lock:
            self._entry((key, revision)).explore_choices = choices

    def album_site_domains(self, revision):
        with self._lock:
            if self._album_domains and self._album_domains[0] == revision:
                return self._album_domains[1]

    def store_album_site_domains(self, revision, domains):
        with self._lock:
            self._album_domains = revision, domains

    def bookmark_index(self, key, revision, load):
        with self._lock:
            cached = self._bookmark_indexes.get(key)
            if cached is not None and cached[0] == revision:
                return cached[1]
        index = load()
        with self._lock:
            self._bookmark_indexes[key] = revision, index
        return index

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._album_domains = None
            self._bookmark_indexes.clear()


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

    def __init__(self, database: ResourceDatabase, *, eagle_allowed: bool | None = None):
        self.database = database
        self._fixed_eagle_visibility = eagle_allowed
        self._browse_cache = _browse_cache_for(database)

    def _eagle_allowed(self) -> bool:
        if self._fixed_eagle_visibility is not None:
            return self._fixed_eagle_visibility
        return EagleLibraryService(self.database).visibility()["allowed"]

    def _visibility_sql(self, alias="i") -> str:
        if self._eagle_allowed():
            return "1=1"
        return (f"(NOT EXISTS (SELECT 1 FROM catalog_origins eg WHERE eg.catalog_item_id={alias}.id "
                "AND eg.source_kind='eagle') OR EXISTS (SELECT 1 FROM catalog_origins other "
                f"WHERE other.catalog_item_id={alias}.id AND other.source_kind!='eagle' AND other.stale=0))")

    @staticmethod
    def mark_browse_data_changed(database: ResourceDatabase, *, connection=None, activity_only=False) -> None:
        """Invalidate Catalog metadata in this and other application processes.

        Navigator requests may be served by a web process while synchronization
        happens in a worker process.  The persisted revision makes the next
        read in either process discard its local LRU entries; clearing here
        avoids even that one-request delay in the process that performed the
        mutation.
        """
        if connection is None:
            with database.write_transaction() as conn:
                CatalogService.mark_browse_data_changed(database, connection=conn, activity_only=activity_only)
            return
        revision = new_id()
        connection.execute(
            text(
                """
                INSERT INTO runtime_state(component,heartbeat_at,metadata_json)
                VALUES(:component,:now,:revision)
                ON CONFLICT(component) DO UPDATE SET
                    heartbeat_at=excluded.heartbeat_at,
                    metadata_json=CASE WHEN :activity_only THEN json_set(
                        excluded.metadata_json, '$.catalog_revision', COALESCE(
                            json_extract(runtime_state.metadata_json,'$.catalog_revision'),
                            json_extract(runtime_state.metadata_json,'$.revision'), ''))
                        ELSE excluded.metadata_json END
                """
            ),
            {
                "component": CATALOG_BROWSE_CACHE_COMPONENT,
                "now": utc_now_text(),
                "revision": json.dumps({"revision": revision, "catalog_revision": revision}, separators=(",", ":")),
                "activity_only": activity_only,
            },
        )
        if not activity_only:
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

    def catalog_revision(self) -> str:
        """Revision for metadata unaffected by opening items or changing favorites."""
        revision = _json(self._browse_revision(), {})
        return revision.get("catalog_revision", revision.get("revision", ""))

    def bookmark_recommendation_index(self, query: CatalogQuery, load):
        return self._browse_cache.bookmark_index((query.mode, query.archive), self.catalog_revision(), load)

    def _navigator_cache_context(self, query):
        normalized = replace(query, sources=tuple(sorted(query.sources)))
        revision = self._browse_revision() if query.favorite or query.unviewed else self.catalog_revision()
        return (f"{normalized.filter_signature()}:eagle={self._eagle_allowed()}", revision)

    def eagle_album_site_domains(self, query: CatalogQuery, *, eagle_allowed: bool) -> dict[str, str]:
        if not eagle_allowed or query.media not in {'', 'album'}:
            return {}
        revision = self.catalog_revision()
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

    def has_large_inventory(self) -> bool:
        with self.database.engine.connect() as conn:
            return conn.exec_driver_sql('SELECT 1 FROM catalog_items LIMIT 1 OFFSET 10000').scalar() is not None

    def prepared_total(self, query):
        context = self._navigator_cache_context(query)
        count = self._browse_cache.get_total(*context)
        return home_cache.load(self.database, 'navigator:total', context) if count is None else count

    def folder_children(self, parent: str = "", *, limit: int = 24, archive: str = "active", context: CatalogQuery | None = None) -> list[dict[str, Any]]:
        """Show direct Chrome folder children while counting bookmarked items below them."""
        parent = parent.strip()[:500]
        context_clause, context_params = '1=1', {}
        cache_context = None
        if context and context.channel:
            from .workbench import _mode_sql
            if 'bookmarks' not in context.sources:
                return []
            if context.channel == 'video' and not parent and limit == 24:
                cache_context = self.catalog_revision(), context.channel, context.mode, archive
                cached = home_cache.load(self.database, 'navigator:bookmark_roots', cache_context)
                if isinstance(cached, list):
                    return cached
            from .channels import MEDIA_CHANNELS
            context_clause, context_params = _mode_sql(self.database, context.mode,
                                                      context.channel if context.channel in MEDIA_CHANNELS else '')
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
            children = [
                {"name": row["name"], "path": f"{parent} / {row['name']}" if parent else row["name"], "count": row["item_count"]}
                for row in rows
            ]
        if cache_context:
            home_cache.store(self.database, 'navigator:bookmark_roots', cache_context, children)
        return children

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
        search_reason = result.pop("search_reason", None)
        match_reason = None
        for field, label, key in _MATCH_REASON_FIELDS:
            value = str(result.pop(key, "") or "")
            if match_reason or _MATCH_MARKER_START not in value:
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
        if not match_reason and search_reason:
            _, field, excerpt = search_reason.split("\x1f", 2)
            match_reason = {"field": field, "label": MATCH_NAMES[field], "excerpt": " ".join(excerpt.split())[:360]}
        result["tags"] = [tag for tag in str(result.pop("tag_names", "") or "").split("\x1f") if tag]
        result["sources"] = [source for source in str(result.pop("source_names", "") or "").split(",") if source]
        result["favorite"] = bool(result.get("favorite"))
        result["hidden"] = bool(result.get("hidden"))
        result["metadata"] = _json(result.pop("metadata_json", "{}"), {})
        if match_reason:
            result["match_reason"] = match_reason
        return result

    def membership_query(self, query: CatalogQuery, *, candidate_ids=None, prefer_capture_index=False):
        """Compile an unpaged item set with the same filters as Navigator."""
        joins, conditions, params, _rank, _match, prefix, _eagle = self._selection_plan(query, search_details=False)
        source = "catalog_items i"
        if candidate_ids is not None:
            params["membership_candidates"] = json.dumps(sorted(candidate_ids))
            source = "json_each(:membership_candidates) candidate CROSS JOIN catalog_items i ON i.id=candidate.value"
        elif prefer_capture_index and query.added_from:
            source += " INDEXED BY idx_catalog_items_captured"
        return f"{prefix} SELECT DISTINCT i.id FROM {source} {' '.join(joins)} WHERE {' AND '.join(conditions)}", params

    @staticmethod
    def _album_collapse_scope(query, *, browse_results, eagle_allowed):
        from .channels import MEDIA_CHANNELS
        mixed_eagle = (browse_results and eagle_allowed and 'eagle' in query.sources
                       and not (query.media or query.item_type or query.channel in MEDIA_CHANNELS)
                       and not query.target.startswith('eagle_folder:'))
        if not query.album_reading and (query.presentation == 'works' or mixed_eagle):
            return replace(query, presentation='', channel='', media='', item_type='album', cursor='')
        return None

    def quick_explore_choices(self, query, field):
        return self._quick_explore_choices({field: query})[field]

    def quick_explore_rows(self, query):
        from .quick_explore import ROWS, choice_query

        queries = {field: base for field, _ in ROWS if (base := choice_query(query, field)) is not None}
        return self._quick_explore_choices(queries)

    def _quick_explore_choices(self, queries):
        from .quick_explore import count_choice_fields

        results, misses = {}, {}
        publishing = home_cache.is_publishing()
        for field, query in queries.items():
            key, revision = self._navigator_cache_context(query)
            context = f'{key}:explore={field}', revision
            choices = self._browse_cache.get_explore_choices(*context)
            if choices is None or publishing:
                prepared = home_cache.load(self.database, 'navigator:explore', context)
                if prepared is not None:
                    choices = tuple(tuple(choice) for choice in prepared)
                elif choices is None:
                    _, fields = misses.setdefault((key, revision), (query, {}))
                    fields[field] = context
                    continue
                else:
                    home_cache.store(self.database, 'navigator:explore', context, choices)
                self._browse_cache.store_explore_choices(*context, choices)
            results[field] = choices

        for query, fields in misses.values():
            for field, choices in count_choice_fields(self, query, tuple(fields)).items():
                context = fields[field]
                home_cache.store(self.database, 'navigator:explore', context, choices)
                self._browse_cache.store_explore_choices(*context, choices)
                results[field] = choices
        return results

    def keyword_membership_query(self, keywords, *, attribute_scope='effective'):
        prefix, params = compile_search(self.database, keywords, attribute_scope=attribute_scope)
        return (f"{prefix} SELECT id FROM search_ids" if prefix else "SELECT NULL AS id WHERE 0"), params

    def _selection_plan(self, query, candidate_ids=None, *, browse_results=False,
                        check_members_per_item=False, search_details=True):
        params: dict[str, Any] = {"limit": query.limit + 1, "seed": query.seed or 1}
        joins = ["LEFT JOIN item_user_state us ON us.catalog_item_id=i.id"]
        conditions = ["i.is_deleted=0", "COALESCE(us.hidden,0)=0"]
        if query.mode:
            from .modes import ModeService
            mode_clause, mode_params = ModeService(self.database).predicate(query.mode)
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
            parent_sql, parent_params = self.membership_query(parent_query)
            parent_sql = re.sub(r':([a-zA-Z_]\w*)', lambda match: ':works_' + match[1], parent_sql)
            params.update({'works_' + key: value for key, value in parent_params.items()})
            if check_members_per_item:
                # An ordered page can stop early. Check only the candidates
                # it reaches through the existing member-to-album index.
                conditions.append('''NOT EXISTS (SELECT 1 FROM catalog_album_members am
                    WHERE am.member_id=i.id AND EXISTS (
                        SELECT 1 FROM (''' + parent_sql + ''') work WHERE work.id=am.album_id
                    ))''')
            else:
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
        if query.q:
            search_prefix, search_params = compile_search(
                self.database, [query.q], details=search_details, attribute_scope=query.attribute_scope,
            )
            params.update(search_params)
            if search_prefix:
                joins.append("JOIN search_ids found ON found.id=i.id")
                if search_details:
                    joins.append("LEFT JOIN search_rank ranked ON ranked.id=i.id")
                    params["album_exact"] = query.q.lower()
                    rank_expression = ("CASE WHEN i.item_type='album' AND lower(i.title)=:album_exact "
                                       "THEN -1000000 ELSE COALESCE(ranked.rank,0) END")
                    match_select = """
                        ranked.title AS fts_matched_title, ranked.description AS fts_matched_description,
                        ranked.tags AS fts_matched_tags, ranked.content AS fts_matched_content,
                        found.reason AS search_reason,
                    """
            else:
                conditions.append("0=1")

        return joins, conditions, params, rank_expression, match_select, search_prefix, eagle_allowed

    @staticmethod
    def _ordering(query, rank_expression, params, profile=None, eagle_allowed=True):
        secondary_expression = None

        if query.sort == "page_order":
            sort_expression, direction = "flowinone_natural_key(i.title)", "ASC"
        elif query.sort == 'series_order' and query.target.startswith('collection:series-'):
            sort_expression, direction = (
                '(SELECT season*10000+episode FROM catalog_series_members WHERE catalog_item_id=i.id)', 'ASC',
            )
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

    def ordered_neighbors(self, query: CatalogQuery, item_id: str, window: int) -> dict | None:
        """Find the current position and a bounded slice of the same ordered list."""
        profile = None
        if query.sort == 'personalized':
            from .preferences import load_profile

            with self.database.engine.connect() as conn:
                profile = load_profile(conn, query.mode)
        joins, conditions, params, rank, _, prefix, eagle_allowed = self._selection_plan(
            query, browse_results=True, search_details=query.sort == 'relevance',
        )
        sort, direction, secondary, id_direction = self._ordering(query, rank, params, profile, eagle_allowed)
        tie = f'{secondary} {direction}, ' if secondary else ''
        with self.database.engine.connect() as conn:
            rows = conn.execute(text(f"""
                WITH ranked AS MATERIALIZED (
                    {prefix}
                    SELECT i.id, LAG(i.id) OVER ordered AS previous, LEAD(i.id) OVER ordered AS next,
                           ROW_NUMBER() OVER ordered AS position, COUNT(*) OVER () AS total
                    FROM catalog_items i {' '.join(joins)} WHERE {' AND '.join(conditions)}
                    WINDOW ordered AS (ORDER BY ({sort}) {direction}, {tie}i.id {id_direction})
                ), anchor AS (
                    SELECT *, max(1, min(position - :window / 2, total - :window + 1)) AS first
                    FROM ranked WHERE id=:current_item_id
                )
                SELECT ranked.id AS entry_id, anchor.id, anchor.previous, anchor.next, anchor.position, anchor.total
                FROM anchor JOIN ranked ON ranked.position >= anchor.first
                    AND ranked.position < anchor.first + :window
                ORDER BY ranked.position
            """), {**params, 'current_item_id': item_id, 'window': window}).mappings().all()
        if not rows:
            return None
        return {**{key: rows[0][key] for key in ('id', 'previous', 'next', 'position', 'total')},
                'entries': [row['entry_id'] for row in rows]}

    def list(
        self,
        query: CatalogQuery,
        *,
        candidate_ids: tuple[str, ...] | None = None,
        include_facets: bool = True,
        include_items: bool = True,
        include_total: bool = True,
        prepare_first_page: bool = False,
        include_explore_choices: bool = False,
    ) -> dict[str, Any]:
        """Read a page or prepare its exact total and first-page IDs."""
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
            search_details=include_items or prepare_first_page,
            check_members_per_item=(include_items and not include_total and bool(query.mode)
                                    and not query.q and query.sort == 'recently_added'),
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
            if query.sort == 'recently_added':
                # Allow the recency index to seek directly to the cursor date.
                page_conditions.append(f"({sort_expression}) {comparator}= :cursor_sort")

        eagle_clause = "" if eagle_allowed else "AND o.source_kind!='eagle'"
        secondary_select = f'{secondary_expression} AS preference_added,' if secondary_expression else ''
        secondary_order = f'preference_added {direction},' if secondary_expression else ''
        cache_context = self._navigator_cache_context(query) if candidate_ids is None and (
            include_total or include_facets or prepare_first_page or (include_items and not cursor and query.channel == 'video')
        ) else None
        facets = None
        if cache_context and include_facets and include_explore_choices and query.channel == 'video':
            # When the scopes are identical, the facet totals replace a second membership scan.
            facets = self.facets(query, include_explore_choices=True)
        page_context = None
        prepared_ids = None
        if (include_items or prepare_first_page) and cache_context and query.channel == 'video' and (
            not cursor and not query.reverse and query.sort == 'recently_added' and query.limit <= NAVIGATOR_PAGE_MAX
        ):
            page_context = cache_context
            saved_page = home_cache.load(self.database, 'navigator:page', page_context)
            if isinstance(saved_page, list) and all(isinstance(item_id, str) for item_id in saved_page):
                prepared_ids = saved_page
        page_filter = ' AND '.join(page_conditions)
        page_joins = ' '.join(joins)
        order_by = f"sort_value {direction}, {secondary_order} i.id {id_direction}"
        card_columns = f"""
            SELECT i.*, COALESCE(us.favorite,0) AS favorite, COALESCE(us.hidden,0) AS hidden,
                   COALESCE(us.open_count,0) AS open_count, us.last_viewed_at,
                   ({sort_expression}) AS sort_value,
                   {secondary_select}
                   {match_select}
                   (SELECT GROUP_CONCAT(name, char(31)) FROM (SELECT DISTINCT t.name AS name FROM catalog_tags t JOIN catalog_item_tags it ON it.tag_id=t.id WHERE it.catalog_item_id=i.id ORDER BY t.name)) AS tag_names,
                   (SELECT GROUP_CONCAT(DISTINCT source_kind) FROM catalog_origins o WHERE o.catalog_item_id=i.id AND o.stale=0 {eagle_clause} AND {origin_archive_sql('o', query.archive)}) AS source_names
        """
        total = self._browse_cache.get_total(*cache_context) if cache_context else None
        if cache_context and (total is None or home_cache.is_publishing()):
            prepared = home_cache.load(self.database, 'navigator:total', cache_context)
            if prepared is not None:
                total = prepared
                self._browse_cache.store_total(*cache_context, total)
            elif total is not None:
                home_cache.store(self.database, 'navigator:total', cache_context, total)
        needs_total = include_total and total is None
        new_page_ids = None
        rows = []
        with self.database.engine.connect() as conn:
            if prepare_first_page and page_context and prepared_ids is None:
                if include_items:
                    conn.exec_driver_sql("BEGIN")
                ids_sql = f"""{search_prefix} SELECT i.id FROM catalog_items i {page_joins}
                    WHERE {page_filter}
                    ORDER BY ({sort_expression}) {direction}, i.id {id_direction} LIMIT :limit"""
                new_page_ids = list(conn.execute(text(ids_sql), {**params, 'limit': NAVIGATOR_PAGE_MAX + 1}).scalars())
                prepared_ids = new_page_ids
            if include_items:
                page_source = "catalog_items i"
                card_prefix, card_joins, card_filter = search_prefix, page_joins, page_filter
                if prepared_ids is not None:
                    # A cold visit already selected the IDs for the shared
                    # cache. Hydrate that slice in the same read snapshot.
                    page_source = "json_each(:prepared_ids) prepared CROSS JOIN catalog_items i ON i.id=prepared.value"
                    params['prepared_ids'] = json.dumps(prepared_ids[:query.limit + 1])
                elif not query.q and (page_context or not include_total):
                    # Sort IDs before loading card metadata and aggregates.
                    secondary_column = f', {secondary_expression} AS preference_added' if secondary_expression else ''
                    card_prefix = f"""WITH live_page AS MATERIALIZED (
                        SELECT i.id, ({sort_expression}) AS sort_value{secondary_column} FROM catalog_items i {page_joins}
                        WHERE {page_filter} ORDER BY {order_by} LIMIT :limit
                    )"""
                    page_source = "live_page p CROSS JOIN catalog_items i ON i.id=p.id"
                    card_joins, card_filter = "LEFT JOIN item_user_state us ON us.catalog_item_id=i.id", "1=1"
                sql = f"""{card_prefix} {card_columns}
                    FROM {page_source} {card_joins} WHERE {card_filter}
                    ORDER BY {order_by} LIMIT :limit"""
                rows = list(conn.execute(text(sql), params).mappings())
            if needs_total:
                count_sql = f"{search_prefix} SELECT COUNT(DISTINCT i.id) FROM catalog_items i {' '.join(joins)} WHERE {' AND '.join(filter_conditions)}"
                count_params = {key: value for key, value in params.items() if key not in {"limit", "cursor_sort", "cursor_id"}}
                total = int(conn.execute(text(count_sql), count_params).scalar() or 0)
        if needs_total and cache_context:
            home_cache.store(self.database, 'navigator:total', cache_context, total)
            self._browse_cache.store_total(*cache_context, total)
        if new_page_ids is not None:
            home_cache.store(self.database, 'navigator:page', page_context, new_page_ids)
        has_more = len(rows) > query.limit
        rows = rows[: query.limit]
        preference_cursor = {'preference_revision': profile.revision} if profile else {}
        if secondary_expression and rows:
            preference_cursor['preference_added'] = rows[-1]['preference_added']
        next_cursor = self._encode_cursor(query, rows[-1]["sort_value"], rows[-1]["id"], **preference_cursor) if has_more and rows else None
        items = [self._row(row) for row in rows]
        coverage = None
        if items or (query.sort == 'website_views' and include_total):
            with self.database.engine.connect() as conn:
                items, coverage = self._decorate_page(
                    conn, items, query, profile, eagle_allowed,
                    coverage_sql=(
                        f"{search_prefix} SELECT COUNT(DISTINCT i.id) FROM catalog_items i "
                        f"{' '.join(joins)} WHERE {' AND '.join(filter_conditions)} AND ({sort_expression})>=0"
                    ) if query.sort == 'website_views' and include_total else None,
                    params=params,
                )
        return {
            "items": items, "next_cursor": next_cursor, "total_estimate": total, "query": query.public_dict(),
            "website_metrics_known": coverage, "preference_profile": profile.public() if profile else None,
            "facets": (facets if facets is not None else self.facets(query)) if include_facets else {},
        }

    @staticmethod
    def _decorate_page(conn, items, query, profile, eagle_allowed, *, coverage_sql, params):
        from .classification import decorate_items
        from .preferences import features, decorate_feedback

        item_features = {item['id']: features(item['title'], item['tags']) for item in items} if profile else None
        items = decorate_items(conn, items)
        decorate_feedback(conn, items, query.mode, profile=profile, item_features=item_features)
        if query.sort == 'website_views':
            from .web_metrics import decorate_metrics
            decorate_metrics(conn, items, query, eagle_allowed)
        coverage = int(conn.execute(text(coverage_sql), params).scalar() or 0) if coverage_sql else None
        return items, coverage

    def image_sequence(self, query: CatalogQuery) -> list[str]:
        """Snapshot image order with the exact browse membership and ordering plan."""
        viewer_sources = {'eagle'} if query.album_reading else {'local', 'eagle'}
        if 'eagle' in query.sources and not self._eagle_allowed():
            viewer_sources.remove('eagle')
        image_sources = viewer_sources.intersection(query.sources)
        if not image_sources:
            return []
        joins, conditions, params, rank, match_select, prefix, eagle_allowed = self._selection_plan(query, browse_results=True)
        conditions.append("i.item_type='image'")
        conditions.append(f"""EXISTS (
            SELECT 1 FROM catalog_origins o WHERE o.catalog_item_id=i.id
            AND o.source_kind IN (SELECT value FROM json_each(:image_sources))
            AND o.stale=0 AND {origin_archive_sql('o', query.archive)}
        )""")
        params['image_sources'] = json.dumps(sorted(image_sources))
        profile = None
        if query.sort == 'personalized':
            from .preferences import load_profile
            with self.database.engine.connect() as conn:
                profile = load_profile(conn, query.mode or 'non-h')
        order, direction, secondary, id_direction = self._ordering(query, rank, params, profile, eagle_allowed)
        secondary_order = f', ({secondary}) {direction}' if secondary else ''
        sql = f"""{prefix} SELECT i.id, i.item_type, i.media_category, {match_select} i.title FROM catalog_items i {' '.join(joins)}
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
                    if source != 'eagle' or eagle_allowed:
                        origins.setdefault(item_id, set()).add(source)
            for row in chunk:
                sources = list(query.sources)
                if query.q and row.get('match_reason', {}).get('field') == 'content' and 'resources' in sources:
                    sources.remove('resources')
                    sources.insert(0, 'resources')
                chosen = next((source for source in sources if source in origins.get(row['id'], {})), None)
                if chosen in image_sources:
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

    @staticmethod
    def _facet_scope(query):
        # Ordinary facets are already mode-wide; channel facets depend on the
        # selected sources and album reading target, but not page-level filters.
        return CatalogQuery.create(channel=query.channel, mode=query.mode, archive=query.archive,
                                   sources=query.sources if query.channel else CATALOG_SOURCES,
                                   album_reading=query.album_reading,
                                   target=query.target if query.album_reading else '')

    def has_prepared_explore(self, query):
        from .quick_explore import ROWS, choice_query

        context = self._navigator_cache_context(self._facet_scope(query))
        if not (self._browse_cache.get_facets(*context) or home_cache.has(self.database, 'navigator:facets', context)):
            return False
        for field, _ in ROWS:
            base = choice_query(query, field)
            if base is None:
                continue
            key, revision = self._navigator_cache_context(base)
            context = key + f':explore={field}', revision
            if (self._browse_cache.get_explore_choices(*context) is None
                    and not home_cache.has(self.database, 'navigator:explore', context)):
                return False
        return True

    def facets(self, query: CatalogQuery, *, include_explore_choices: bool = False) -> dict[str, Any]:
        """Return catalog facets with live sync state kept outside the cache."""
        scope = self._facet_scope(query)
        context = self._navigator_cache_context(scope)
        share_explore = include_explore_choices and scope.channel == 'video' and not scope.album_reading
        cached = self._browse_cache.get_facets(*context)
        if cached is None or home_cache.is_publishing():
            prepared = home_cache.load(self.database, 'navigator:facets', context)
            if prepared is None:
                if cached is None:
                    explore_fields = []
                    if share_explore:
                        from .quick_explore import ROWS, choice_query

                        signature = scope.filter_signature()
                        for field, _ in ROWS:
                            base = choice_query(query, field)
                            if base is None or base.filter_signature() != signature:
                                continue
                            explore_context = f'{context[0]}:explore={field}', context[1]
                            if (self._browse_cache.get_explore_choices(*explore_context) is None
                                    and not home_cache.has(self.database, 'navigator:explore', explore_context)):
                                explore_fields.append(field)
                    cached = self._compute_facets(scope, explore_fields=explore_fields, context=context)
                home_cache.store(self.database, 'navigator:facets', context, vars(cached))
            else:
                cached = _CachedFacets(**{key: tuple(tuple(pair) for pair in values)
                                          for key, values in prepared.items()})
            self._browse_cache.store_facets(*context, cached)
        if share_explore and query.filter_signature() == scope.filter_signature():
            self._browse_cache.store_total(*context, sum(count for _, count in cached.types))
        return {**cached.as_dict(), "sync": self.sync_status()}

    def _compute_facets(self, query: CatalogQuery, *, explore_fields=(), context=None) -> _CachedFacets:
        if query.channel:
            return self._channel_facets(query, explore_fields=explore_fields, context=context)
        origin_visibility = "1=1" if self._eagle_allowed() else "source_kind!='eagle'"
        archive_clause = origin_archive_sql('catalog_origins', query.archive)
        visibility = (self._visibility_sql() + " AND EXISTS (SELECT 1 FROM catalog_origins "
                      "WHERE catalog_item_id=i.id AND stale=0 AND " + origin_visibility + " AND " + archive_clause + ")")
        mode_clause, mode_params = '1=1', {}
        if query.mode:
            from .modes import ModeService
            mode_clause, mode_params = ModeService(self.database).predicate(query.mode)
            visibility += f' AND {mode_clause}'
        from .aliases import tag_display_sql
        with self.database.engine.connect() as conn:
            sources = tuple(tuple(row) for row in conn.execute(text(
                "SELECT source_kind,COUNT(DISTINCT catalog_item_id) "
                f"FROM catalog_origins WHERE stale=0 AND {origin_visibility} AND {archive_clause} "
                f"AND catalog_item_id IN (SELECT i.id FROM catalog_items i WHERE {mode_clause}) GROUP BY source_kind"
            ), mode_params))
            rows = conn.execute(text(f'''WITH visible AS MATERIALIZED (
                    SELECT i.id, i.item_type, i.is_deleted FROM catalog_items i WHERE {visibility}
                ), labels AS MATERIALIZED (
                    SELECT t.id, {tag_display_sql('t.name')} AS label FROM catalog_tags t
                ), top_tags AS (
                    SELECT l.label, COUNT(DISTINCT v.id) AS count
                    FROM visible v CROSS JOIN catalog_item_tags it ON it.catalog_item_id=v.id
                    JOIN labels l ON l.id=it.tag_id
                    GROUP BY l.label ORDER BY count DESC, l.label LIMIT 100
                )
                SELECT 'types' AS facet, item_type AS name, COUNT(*) AS count
                    FROM visible WHERE is_deleted=0 GROUP BY item_type
                UNION ALL SELECT 'tags', label, count FROM top_tags
                ORDER BY facet, count DESC, name
            '''), mode_params).all()
        return _CachedFacets(
            sources=sources,
            types=tuple(sorted((name, count) for facet, name, count in rows if facet == 'types')),
            tags=tuple((name, count) for facet, name, count in rows if facet == 'tags'),
        )

    def _channel_facets(self, query: CatalogQuery, *, explore_fields=(), context=None) -> _CachedFacets:
        """Compute all channel facets from one materialized membership set."""
        from .aliases import AliasMap, tag_display_sql
        from .quick_explore import is_explore_tag, video_choice_aggregates

        selected, params = self.membership_query(query)
        origin_visibility = "1=1" if self._eagle_allowed() else "o.source_kind!='eagle'"
        archive_clause = origin_archive_sql('o', query.archive)
        ctes, explore_queries, explore_params = video_choice_aggregates(explore_fields)
        params.update(explore_params)
        if 'tags' in explore_fields:
            ctes.extend(['''choices AS MATERIALIZED (
                SELECT id,label,flowinone_label(label) AS choice FROM labels
            )''', '''tagged AS MATERIALIZED (
                SELECT it.item_id,l.label,l.choice FROM item_tags it
                CROSS JOIN choices l ON l.id=it.tag_id
            )'''])
            explore_queries.append("SELECT 'explore_tags',MIN(label),COUNT(DISTINCT item_id) FROM tagged GROUP BY choice")
            tag_rows = 'tagged'
        else:
            tag_rows = 'item_tags it JOIN labels l ON l.id=it.tag_id'
        extra_ctes = ''.join(f', {cte}' for cte in ctes)
        explore_sql = ''.join(f' UNION ALL {select}' for select in explore_queries)
        sql = f'''WITH selected AS MATERIALIZED ({selected}),
            item_tags AS MATERIALIZED (
                SELECT s.id AS item_id,it.tag_id FROM selected s
                CROSS JOIN catalog_item_tags it ON it.catalog_item_id=s.id
            ), labels AS MATERIALIZED (
                SELECT t.id,{tag_display_sql('t.name')} AS label FROM catalog_tags t
                WHERE t.id IN (SELECT DISTINCT tag_id FROM item_tags)
            ){extra_ctes}, top_tags AS (
                SELECT label,COUNT(DISTINCT item_id) AS count FROM {tag_rows}
                GROUP BY label ORDER BY count DESC,label LIMIT 100
            )
            SELECT 'sources' AS facet,o.source_kind AS name,COUNT(DISTINCT s.id) AS count
            FROM selected s CROSS JOIN catalog_origins o ON o.catalog_item_id=s.id
            WHERE o.stale=0 AND {origin_visibility} AND {archive_clause} GROUP BY o.source_kind
            UNION ALL
            SELECT 'types',i.item_type,COUNT(*) FROM selected s
            CROSS JOIN catalog_items i ON i.id=s.id GROUP BY i.item_type
            UNION ALL
            SELECT 'tags',label,count FROM top_tags
            {explore_sql}
            ORDER BY facet,count DESC,name'''
        facets = {'sources': [], 'types': [], 'tags': []}
        explore = {field: [] for field in explore_fields}
        with self.database.engine.connect() as conn:
            aliases = AliasMap(conn) if 'people' in explore else None
            for facet, name, count in conn.execute(text(sql), params):
                if facet in facets:
                    facets[facet].append((name, count))
                    continue
                field = facet.removeprefix('explore_')
                if field == 'people':
                    name = aliases.canonical('people', name)
                if field != 'tags' or is_explore_tag(name):
                    explore[field].append((name, count))
        for field, values in explore.items():
            explore_context = f'{context[0]}:explore={field}', context[1]
            choices = tuple(values)
            self._browse_cache.store_explore_choices(*explore_context, choices)
            home_cache.store(self.database, 'navigator:explore', explore_context, choices)
        return _CachedFacets(sources=tuple(sorted(facets['sources'])),
                             types=tuple(sorted(facets['types'])), tags=tuple(facets['tags']))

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
                text(f"SELECT i.*,COALESCE(us.favorite,0) favorite,COALESCE(us.hidden,0) hidden,COALESCE(us.open_count,0) open_count,us.last_viewed_at,'' tag_names,'' source_names FROM catalog_items i LEFT JOIN item_user_state us ON us.catalog_item_id=i.id WHERE i.id=:id AND i.is_deleted=0 AND {visibility}"),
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
        with user_state_transaction(self.database, activity_only=event_type not in {"hide", "unhide"}) as conn:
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
