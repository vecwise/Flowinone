"""Explainable item-to-item relations for renderer recommendations."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from dataclasses import replace
from itertools import combinations
from typing import Any

from sqlalchemy import text

from src.flowinone.bookmarks.auto_tags import AUTO_TAG_SOURCE
from src.flowinone.resource_library.database import ResourceDatabase
from src.flowinone.identifiers import utc_now_text

from .aliases import AliasMap
from .browse import CatalogService
from .query import CatalogQuery
from .recommendation_reasons import recommendation_reason


BOOKMARK_ROOT_TAG = "bookmarks bar"


def _tokens(value: str) -> set[str]:
    return {token.casefold() for token in re.findall(r"[\w\u3400-\u9fff]{3,}", value or "")}


def _metadata_features(title: str, tags: set[str]) -> set[str]:
    return {f"tag:{tag}" for tag in tags} | {f"word:{word}" for word in _tokens(title)}


def _metadata_match(left: set[str], right: set[str], *, same_source: bool) -> tuple[float, dict[str, Any]] | None:
    shared = left & right
    if not shared:
        return None
    score = min(1.0, len(shared) / len(left | right) + (0.1 if same_source else 0.0))
    if score < 0.25:
        return None
    return score, {"shared": sorted(shared)[:8], "same_source": same_source}


class DiscoveryService:
    """Build bounded, versioned, explainable metadata relations."""

    version = "metadata-v1"

    def __init__(self, database: ResourceDatabase):
        self.database = database
        self.catalog = CatalogService(database)

    def rebuild_item_relations(self, *, limit: int = 20_000) -> dict[str, int]:
        with self.database.engine.connect() as conn:
            rows = list(
                conn.execute(
                    text(
                        """
                        SELECT i.id,i.title,i.browse_mode,
                               COALESCE((SELECT GROUP_CONCAT(t.normalized_name,char(31)) FROM catalog_tags t JOIN catalog_item_tags it ON it.tag_id=t.id WHERE it.catalog_item_id=i.id AND it.source!=:auto_source),'') AS tags,
                               COALESCE((SELECT GROUP_CONCAT(DISTINCT source_kind) FROM catalog_origins o WHERE o.catalog_item_id=i.id AND stale=0),'') AS sources
                        FROM catalog_items i WHERE i.is_deleted=0 LIMIT :limit
                        """
                    ),
                    {"limit": max(1, min(limit, 100_000)), "auto_source": AUTO_TAG_SOURCE},
                ).mappings()
            )
        features: dict[str, set[str]] = {}
        buckets: dict[tuple[str, str], list[str]] = defaultdict(list)
        source_sets: dict[str, set[str]] = {}
        for row in rows:
            tags = {tag for tag in str(row["tags"]).split("\x1f") if tag}
            sources = {source for source in str(row["sources"]).split(",") if source}
            if "bookmarks" in sources:
                tags.discard(BOOKMARK_ROOT_TAG)
            feature_set = _metadata_features(row["title"], tags)
            features[row["id"]] = feature_set
            source_sets[row["id"]] = sources
            for feature in feature_set:
                bucket = buckets[row["browse_mode"], feature]
                if len(bucket) < 100:
                    bucket.append(row["id"])
        candidates: set[tuple[str, str]] = set()
        for ids in buckets.values():
            candidates.update(tuple(sorted(pair)) for pair in combinations(ids, 2))
        # Keep only the strongest bounded neighborhood per item. Common folder
        # tags can otherwise produce hundreds of thousands of low-value edges.
        neighborhoods: dict[str, list[tuple[str, float, dict[str, Any]]]] = defaultdict(list)
        for left, right in candidates:
            match = _metadata_match(features[left], features[right], same_source=bool(source_sets[left] & source_sets[right]))
            if match is not None:
                score, reason = match
                neighborhoods[left].append((right, score, reason))
                neighborhoods[right].append((left, score, reason))
        bounded = {
            source: sorted(values, key=lambda value: (-value[1], value[0]))[:12]
            for source, values in neighborhoods.items()
        }
        now = utc_now_text()
        inserted = 0
        with self.database.write_transaction() as conn:
            conn.execute(text("DELETE FROM item_relations WHERE algorithm_version=:version"), {"version": self.version})
            for source, values in bounded.items():
                for target, score, reason in values:
                    conn.execute(
                        text("INSERT INTO item_relations(source_item_id,target_item_id,relation_type,score,reason_json,algorithm_version,computed_at) VALUES(:source,:target,'metadata_similar',:score,:reason,:version,:now)"),
                        {"source": source, "target": target, "score": score, "reason": json.dumps(reason, ensure_ascii=False), "version": self.version, "now": now},
                    )
                    inserted += 1
        return {"items": len(rows), "relations": inserted}

    def related_items(
        self, item_id: str, *, limit: int = 18, context: CatalogQuery | None = None, anchor_source: str = ""
    ) -> list[dict[str, Any]]:
        items, _ = self.related_items_with_scope(item_id, limit=limit, context=context, anchor_source=anchor_source)
        return items

    def related_items_with_scope(
        self, item_id: str, *, limit: int = 18, context: CatalogQuery | None = None, anchor_source: str = ""
    ) -> tuple[list[dict[str, Any]], CatalogQuery]:
        """Return candidates and the scope used to select their launch origins."""
        limit = max(1, min(limit, 100))
        context = context or CatalogQuery()
        source_item = self.catalog.get(item_id)
        mode = source_item["browse_mode"]
        if context.mode == 'music' and self.catalog.matching_ids(context, [item_id]):
            mode = 'music'
        if source_item["hidden"] or (context.mode and context.mode != mode):
            return [], context
        context = replace(context, mode=mode)
        if "bookmarks" in context.sources and context.sources != ("bookmarks",):
            if not anchor_source and mode != 'music':
                origins = self.catalog.get_origins_for_items([item_id], archive=context.archive).get(item_id, {})
                anchor_source = next((source for source in context.sources if source in origins), "")
            if mode == 'music' or anchor_source == "bookmarks" or context.folder or context.item_type == "bookmark":
                context = replace(context, sources=("bookmarks",))
        if context.sources == ("bookmarks",):
            from .bookmark_recommendations import related_bookmarks
            return related_bookmarks(self.catalog, item_id, context, limit), context
        with self.database.engine.connect() as conn:
            rows = list(
                conn.execute(
                    text("SELECT target_item_id,relation_type,score,reason_json FROM item_relations WHERE source_item_id=:id ORDER BY score DESC LIMIT :limit"),
                    {"id": item_id, "limit": max(48, limit * 6)},
                ).mappings()
            )
        matching = self.catalog.matching_ids(context, [row["target_item_id"] for row in rows])
        output = []
        for row in rows:
            if row["target_item_id"] not in matching:
                continue
            try:
                item = self.catalog.get(row["target_item_id"])
            except LookupError:
                continue
            if item["hidden"] or item["browse_mode"] != mode:
                continue
            reason = json.loads(row["reason_json"] or "{}")
            output.append({**item, "relation_type": row["relation_type"], "score": row["score"], "reason": reason,
                           "recommendation_reason": recommendation_reason(reason)})
            if len(output) >= limit:
                return output, context

        # New imports should still lead somewhere before a relation rebuild runs.
        params = {"id": item_id, "candidate_limit": max(100, min(limit * 12, 500)), "mode": mode,
                  "auto_source": AUTO_TAG_SOURCE}
        with self.database.engine.connect() as conn:
            candidates = list(conn.execute(text("""
                WITH base_tags AS (
                    SELECT DISTINCT it.tag_id, t.name FROM catalog_item_tags it
                    JOIN catalog_tags t ON t.id=it.tag_id
                    WHERE it.catalog_item_id=:id AND it.source!=:auto_source
                )
                SELECT i.id, COUNT(DISTINCT tags.tag_id) AS shared_count,
                       JSON_GROUP_ARRAY(DISTINCT base_tags.name) AS shared_tags
                FROM catalog_items i
                JOIN catalog_item_tags tags ON tags.catalog_item_id=i.id AND tags.source!=:auto_source
                JOIN base_tags ON base_tags.tag_id=tags.tag_id
                LEFT JOIN item_user_state state ON state.catalog_item_id=i.id
                WHERE i.id!=:id AND i.is_deleted=0 AND COALESCE(state.hidden,0)=0 AND i.browse_mode=:mode
                  AND EXISTS (SELECT 1 FROM catalog_origins origin
                              WHERE origin.catalog_item_id=i.id AND origin.stale=0)
                GROUP BY i.id
                ORDER BY shared_count DESC, i.captured_at DESC, i.id
                LIMIT :candidate_limit
            """), params).mappings())
            aliases = AliasMap(conn) if candidates else None
        seen = {item["id"] for item in output}
        matching = self.catalog.matching_ids(context, [row["id"] for row in candidates])
        for candidate in candidates:
            if candidate["id"] in seen or candidate["id"] not in matching:
                continue
            try:
                item = self.catalog.get(candidate["id"])
            except LookupError:
                continue
            if item["hidden"] or item["browse_mode"] != mode:
                continue
            shared_tags = json.loads(candidate["shared_tags"])
            if aliases:
                shared_tags = {aliases.canonical('tag', tag) for tag in shared_tags}
            shared_tags = sorted(shared_tags)
            reason = {"shared_tags": shared_tags}
            output.append({**item, "relation_type": "shared_tags", "score": float(candidate["shared_count"]), "reason": reason,
                           "recommendation_reason": recommendation_reason(reason)})
            if len(output) >= limit:
                break
        return output, context
