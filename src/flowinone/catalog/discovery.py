"""Explainable item-to-item relations for renderer recommendations."""

from __future__ import annotations

import json
import re
from collections import defaultdict
from itertools import combinations
from typing import Any

from sqlalchemy import text

from src.flowinone.resource_library.database import ResourceDatabase
from src.flowinone.resource_library.models import utc_now_text

from .browse import CatalogService
from .query import CatalogQuery
from .recommendation_reasons import recommendation_reason


def _tokens(value: str) -> set[str]:
    return {token.casefold() for token in re.findall(r"[\w\u3400-\u9fff]{3,}", value or "")}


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
                        SELECT i.id,i.title,
                               COALESCE((SELECT GROUP_CONCAT(t.normalized_name,char(31)) FROM catalog_tags t JOIN catalog_item_tags it ON it.tag_id=t.id WHERE it.catalog_item_id=i.id),'') AS tags,
                               COALESCE((SELECT GROUP_CONCAT(DISTINCT source_kind) FROM catalog_origins o WHERE o.catalog_item_id=i.id AND stale=0),'') AS sources
                        FROM catalog_items i WHERE i.is_deleted=0 LIMIT :limit
                        """
                    ),
                    {"limit": max(1, min(limit, 100_000))},
                ).mappings()
            )
        features: dict[str, set[str]] = {}
        buckets: dict[str, list[str]] = defaultdict(list)
        source_sets: dict[str, set[str]] = {}
        for row in rows:
            tags = {tag for tag in str(row["tags"]).split("\x1f") if tag}
            title_tokens = _tokens(row["title"])
            feature_set = {f"tag:{tag}" for tag in tags} | {f"word:{word}" for word in title_tokens}
            features[row["id"]] = feature_set
            source_sets[row["id"]] = {source for source in str(row["sources"]).split(",") if source}
            for feature in feature_set:
                if len(buckets[feature]) < 100:
                    buckets[feature].append(row["id"])
        candidates: set[tuple[str, str]] = set()
        for ids in buckets.values():
            candidates.update(tuple(sorted(pair)) for pair in combinations(ids, 2))
        relations: list[tuple[str, str, float, dict[str, Any]]] = []
        for left, right in candidates:
            shared = features[left] & features[right]
            union = features[left] | features[right]
            if not shared or not union:
                continue
            jaccard = len(shared) / len(union)
            same_source = bool(source_sets[left] & source_sets[right])
            score = min(1.0, jaccard + (0.1 if same_source else 0.0))
            if score < 0.25:
                continue
            relations.append((left, right, score, {"shared": sorted(shared)[:8], "same_source": same_source}))
        # Keep only the strongest bounded neighborhood per item. Common folder
        # tags can otherwise produce hundreds of thousands of low-value edges.
        neighborhoods: dict[str, list[tuple[str, float, dict[str, Any]]]] = defaultdict(list)
        for left, right, score, reason in relations:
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
        self, item_id: str, *, limit: int = 18, context: CatalogQuery | None = None
    ) -> list[dict[str, Any]]:
        limit = max(1, min(limit, 100))
        context = context or CatalogQuery()
        source_item = self.catalog.get(item_id)
        with self.database.engine.connect() as conn:
            rows = list(
                conn.execute(
                    text("SELECT target_item_id,relation_type,score,reason_json FROM item_relations WHERE source_item_id=:id ORDER BY score DESC LIMIT :limit"),
                    {"id": item_id, "limit": max(48, limit * 6)},
                ).mappings()
            )
        matching = self.catalog.matching_ids(context, [row["target_item_id"] for row in rows]) if context else None
        output = []
        for row in rows:
            if matching is not None and row["target_item_id"] not in matching:
                continue
            try:
                item = self.catalog.get(row["target_item_id"])
            except LookupError:
                continue
            if item["hidden"]:
                continue
            reason = json.loads(row["reason_json"] or "{}")
            output.append({**item, "relation_type": row["relation_type"], "score": row["score"], "reason": reason,
                           "recommendation_reason": recommendation_reason(reason)})
            if len(output) >= limit:
                return output

        # New imports should still lead somewhere before a relation rebuild runs.
        with self.database.engine.connect() as conn:
            candidates = list(conn.execute(text("""
                WITH base_tags AS (
                    SELECT DISTINCT tag_id FROM catalog_item_tags WHERE catalog_item_id=:id
                )
                SELECT i.id, COUNT(DISTINCT tags.tag_id) AS shared_count
                FROM catalog_items i
                JOIN catalog_item_tags tags ON tags.catalog_item_id=i.id
                JOIN base_tags ON base_tags.tag_id=tags.tag_id
                LEFT JOIN item_user_state state ON state.catalog_item_id=i.id
                WHERE i.id!=:id AND i.is_deleted=0 AND COALESCE(state.hidden,0)=0
                  AND EXISTS (SELECT 1 FROM catalog_origins origin
                              WHERE origin.catalog_item_id=i.id AND origin.stale=0)
                GROUP BY i.id
                ORDER BY shared_count DESC, i.captured_at DESC
                LIMIT :candidate_limit
            """), {"id": item_id, "candidate_limit": max(100, min(limit * 12, 500))}).mappings())
        seen = {item["id"] for item in output}
        matching = self.catalog.matching_ids(context, [row["id"] for row in candidates]) if context else None
        source_tags = set(source_item["tags"])
        for candidate in candidates:
            if candidate["id"] in seen or (matching is not None and candidate["id"] not in matching):
                continue
            try:
                item = self.catalog.get(candidate["id"])
            except LookupError:
                continue
            shared_tags = sorted(source_tags.intersection(item["tags"]))
            reason = {"shared_tags": shared_tags}
            output.append({**item, "relation_type": "shared_tags", "score": float(candidate["shared_count"]), "reason": reason,
                           "recommendation_reason": recommendation_reason(reason)})
            if len(output) >= limit:
                break
        return output
