"""Index inventory: retained canonical items, independent of browsing visibility.

Never scans sources. Source membership counts include stale origins; one item
can belong to several sources, so those counts must not be added together.
"""
from __future__ import annotations

import json
import math
from datetime import datetime
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from sqlalchemy import text

from .browse import CatalogService
from .query import CATALOG_SOURCES

SOURCE_LABELS = {"local": "本機", "eagle": "Eagle", "bookmarks": "Chrome 書籤", "resources": "新增網址"}
STATUS_LABELS = {"normal": "索引正常", "archived": "書籤已封存", "hidden": "已隱藏", "stale": "來源失效", "unavailable": "部分來源暫停"}
SORTS = {"updated": "i.indexed_at DESC,i.id", "title": "i.title COLLATE NOCASE,i.id",
         "type": "i.item_type,i.title COLLATE NOCASE,i.id", "oldest": "i.indexed_at,i.id"}

BASE = """
WITH inventory AS (
 SELECT i.*, COALESCE(u.favorite,0) favorite, COALESCE(u.hidden,0) hidden,
 EXISTS(SELECT 1 FROM catalog_bookmark_archives ba WHERE ba.catalog_item_id=i.id) archived,
 EXISTS(SELECT 1 FROM catalog_origins o WHERE o.catalog_item_id=i.id AND o.stale=1) stale_origin,
 EXISTS(SELECT 1 FROM catalog_origins o WHERE o.catalog_item_id=i.id AND o.stale=0) live_origin
 FROM catalog_items i LEFT JOIN item_user_state u ON u.catalog_item_id=i.id
 WHERE EXISTS(SELECT 1 FROM catalog_origins o WHERE o.catalog_item_id=i.id)
)
"""
STATES = {"archived": "i.archived=1", "hidden": "i.hidden=1",
          "stale": "(i.is_deleted=1 OR i.live_origin=0 OR i.stale_origin=1 OR i.availability!='available')"}
STATES["normal"] = "i.hidden=0 AND i.is_deleted=0 AND i.live_origin=1 AND i.availability='available'"


def metadata(raw):
    try:
        value = json.loads(raw or "{}")
        return value if isinstance(value, dict) else {}
    except (ValueError, TypeError):
        return {}


def safe_link(value):
    """Only expose HTTP(S) and same-app absolute paths from stored origins."""
    value = str(value or "")
    if any(ord(char) < 32 for char in value) or "\\" in value:
        return None
    try:
        parsed = urlsplit(value)
    except ValueError:
        return None
    if parsed.scheme in {"http", "https"} and parsed.netloc:
        return value
    if not parsed.scheme and not parsed.netloc and value.startswith("/") and not value.startswith("//"):
        return value
    return None


def display_time(value):
    if not value:
        return "尚無紀錄"
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo:
            return parsed.astimezone(ZoneInfo("Asia/Taipei")).strftime("%Y-%m-%d %H:%M UTC+8")
        return str(value)
    except ValueError:
        return str(value)


class InventoryService:
    def __init__(self, database, *, unavailable_sources=()):
        self.database = database
        self.unavailable_sources = tuple(source for source in CATALOG_SOURCES if source in unavailable_sources)
        self.states = dict(STATES)
        # Only allowlisted source constants are interpolated, never user input.
        sources = ",".join(f"'{source}'" for source in self.unavailable_sources) or "''"
        self.states["unavailable"] = f"EXISTS(SELECT 1 FROM catalog_origins o WHERE o.catalog_item_id=i.id AND o.stale=0 AND o.source_kind IN ({sources}))"
        self.states["normal"] += (f" AND EXISTS(SELECT 1 FROM catalog_origins o WHERE o.catalog_item_id=i.id AND o.stale=0 AND o.source_kind NOT IN ({sources}) AND (o.source_kind!='bookmarks' OR i.archived=0))")

    def overview(self, values=None):
        values = values or {}
        filters = {"q": str(values.get("q") or "").strip()[:300],
                   "source": values.get("source") if values.get("source") in CATALOG_SOURCES else "",
                   "type": str(values.get("type") or "")[:40],
                   "status": values.get("status") if values.get("status") in self.states else "",
                   "sort": values.get("sort") if values.get("sort") in SORTS else "updated"}
        from .classification import parse_attributes, filter_sql, field_choices, country_filter_mode
        filters['attribute'] = parse_attributes(values.getlist('attribute') if hasattr(values, 'getlist') else values.get('attribute'))
        filters['attribute_scope'] = 'members' if values.get('attribute_scope') == 'members' else 'effective'
        filters['country_mode'] = country_filter_mode(values.get('country_mode'), filters['attribute'])
        try:
            page = max(1, min(int(values.get("page", 1)), 1_000_000))
        except (TypeError, ValueError):
            page = 1
        clauses, params = ["1=1"], {}
        if filters["q"]:
            # instr makes %, _ and quotes literal and all inputs remain bound.
            clauses.append("(instr(lower(i.title),lower(:q))>0 OR instr(lower(COALESCE(i.original_url,'')),lower(:q))>0 OR EXISTS(SELECT 1 FROM catalog_origins o WHERE o.catalog_item_id=i.id AND (instr(lower(COALESCE(o.source_path,'')),lower(:q))>0 OR instr(lower(o.metadata_json),lower(:q))>0)))")
            params["q"] = filters["q"]
        if filters["source"]:
            clauses.append("EXISTS(SELECT 1 FROM catalog_origins o WHERE o.catalog_item_id=i.id AND o.source_kind=:source)")
            params["source"] = filters["source"]
        if filters["type"]:
            clauses.append("i.item_type=:type")
            params["type"] = filters["type"]
        if filters["status"]:
            clauses.append(self.states[filters["status"]])
        if filters['attribute']:
            clause, bindings = filter_sql(filters['attribute'], filters['attribute_scope'], filters['country_mode'])
            clauses.append(clause)
            params.update(bindings)
        where = " AND ".join(clauses)
        with self.database.engine.connect() as conn:
            # One read transaction gives totals, facets and rows the same snapshot.
            conn.exec_driver_sql("BEGIN")
            counts = dict(conn.execute(text(BASE + "SELECT COUNT(*) total, " +
                ",".join(f"COALESCE(SUM(CASE WHEN {condition} THEN 1 ELSE 0 END),0) {key}" for key, condition in self.states.items()) +
                " FROM inventory i")).mappings().one())
            source_counts = dict(conn.execute(text("SELECT source_kind,COUNT(DISTINCT catalog_item_id) FROM catalog_origins GROUP BY source_kind")).all())
            types = [dict(row) for row in conn.execute(text(BASE + "SELECT item_type,COUNT(*) count FROM inventory GROUP BY item_type ORDER BY count DESC,item_type")).mappings()]
            total = conn.execute(text(BASE + f"SELECT COUNT(*) FROM inventory i WHERE {where}"), params).scalar_one()
            pages = max(1, math.ceil(total / 50))
            page = min(page, pages)
            rows = conn.execute(text(BASE + f"SELECT i.* FROM inventory i WHERE {where} ORDER BY {SORTS[filters['sort']]} LIMIT 50 OFFSET :offset"), {**params, "offset": (page - 1) * 50}).mappings().all()
            items = self._decorate(conn, rows)
            from .classification import decorate_items
            decorate_items(conn, items)
            fields = field_choices(conn)
        sync = CatalogService(self.database).sync_status()
        sources = [{"key": key, "label": label, "count": source_counts.get(key, 0),
                    "sync": sync.get(key, {}), "synced_display": display_time(sync.get(key, {}).get("synced_at")),
                    "unavailable": key in self.unavailable_sources,
                    "complete": sync.get(key, {}).get("status") == "complete"}
                   for key, label in SOURCE_LABELS.items()]
        return {"counts": counts, "sources": sources, "types": types, "items": items, "fields": fields,
                "filters": filters, "total": total, "page": page, "pages": pages,
                "start": (page - 1) * 50 + 1 if total else 0, "end": min(page * 50, total),
                "status_labels": STATUS_LABELS, "source_labels": SOURCE_LABELS}

    def _decorate(self, conn, rows):
        items = [dict(row) for row in rows]
        if not items:
            return []
        params = {f"id_{index}": item["id"] for index, item in enumerate(items)}
        placeholders = ",".join(f":{key}" for key in params)
        origins = {}
        for row in conn.execute(text(f"SELECT * FROM catalog_origins WHERE catalog_item_id IN ({placeholders}) ORDER BY source_kind,source_key"), params).mappings():
            origin = dict(row)
            origin["metadata"] = metadata(origin.pop("metadata_json"))
            origin["location"] = str(origin["metadata"].get("folder_path") or origin.get("source_path") or origin.get("original_url") or "未記錄位置")
            origin["unavailable"] = origin["source_kind"] in self.unavailable_sources
            origin["link"] = safe_link(origin.get("detail_uri") or origin.get("original_url")) if not origin["stale"] and not origin["unavailable"] else None
            origin["last_seen_display"] = display_time(origin["last_seen_at"])
            origins.setdefault(origin["catalog_item_id"], []).append(origin)
        for item in items:
            item["origins"] = origins.get(item["id"], [])
            item["sources"] = list(dict.fromkeys(o["source_kind"] for o in item["origins"]))
            item["locations"] = list(dict.fromkeys(o["location"] for o in item["origins"]))
            item["statuses"] = [key for key in ("archived", "hidden") if item[key]]
            if item["is_deleted"] or not item["live_origin"] or item["stale_origin"] or item["availability"] != "available":
                item["statuses"].append("stale")
            if any(o["unavailable"] and not o["stale"] for o in item["origins"]):
                item["statuses"].append("unavailable")
            usable_origin = any(not o["stale"] and not o["unavailable"] and
                                (o["source_kind"] != "bookmarks" or not item["archived"])
                                for o in item["origins"])
            if usable_origin and not item["hidden"] and not item["is_deleted"] and item["availability"] == "available":
                item["statuses"].append("normal")
            item["indexed_display"] = display_time(item["indexed_at"])
            item["updated_display"] = display_time(item["source_updated_at"])
            item["can_archive"] = not item["is_deleted"] and any(o["source_kind"] == "bookmarks" and not o["stale"] for o in item["origins"])
        return items

    def get(self, item_id):
        with self.database.engine.connect() as conn:
            conn.exec_driver_sql("BEGIN")
            row = conn.execute(text(BASE + "SELECT * FROM inventory WHERE id=:id"), {"id": item_id}).mappings().first()
            if row is None:
                raise LookupError(item_id)
            item = self._decorate(conn, [row])[0]
            item["tags"] = list(conn.execute(text("SELECT DISTINCT t.name FROM catalog_tags t JOIN catalog_item_tags it ON it.tag_id=t.id WHERE it.catalog_item_id=:id ORDER BY t.name"), {"id": item_id}).scalars())
            from .classification import EAGLE_REFRESH_NOTE_PREFIX, decorate_items
            decorate_items(conn, [item])
            item['metadata_inputs'] = [{**dict(row), 'unrecognized': metadata(row['unrecognized_json'])} for row in conn.execute(
                text('SELECT * FROM catalog_metadata_inputs WHERE catalog_item_id=:id ORDER BY source'), {'id': item_id}).mappings()]
            item['eagle_refresh_notes'] = [row for row in item['metadata_inputs']
                                           if row['source'].startswith(EAGLE_REFRESH_NOTE_PREFIX)]
            from .modes import ModeService
            item['resolved_browse_mode'] = ModeService(self.database).resolved(item_id)
            return item
