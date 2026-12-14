"""Persist browse sessions and named searches independently of Catalog queries."""

from __future__ import annotations

import json
from typing import Any

from sqlalchemy import text

from src.flowinone.identifiers import new_id, utc_now_text
from src.flowinone.resource_library.database import ResourceDatabase

from .query import CatalogQuery, _json


class BrowseHistoryMixin:
    """Persistence methods exposed through the existing CatalogService API."""

    database: ResourceDatabase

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
                {
                    "id": session_id,
                    "query": json.dumps(query.public_dict(), ensure_ascii=False),
                    "signature": query.signature(),
                    "focused": focused,
                    "cursor": str(payload.get("cursor") or "") or None,
                    "scroll": max(0, int(payload.get("scroll_position") or 0)),
                    "status": str(payload.get("status") or "active"),
                    "now": now,
                },
            )
        return self.get_session(session_id)

    def get_session(self, session_id: str) -> dict[str, Any]:
        with self.database.engine.connect() as conn:
            row = conn.execute(text("SELECT * FROM browse_sessions WHERE id=:id"), {"id": session_id}).mappings().first()
        if row is None:
            raise LookupError(session_id)
        return self._session_result(row)

    @staticmethod
    def _session_result(row) -> dict[str, Any]:
        result = dict(row)
        result["query"] = _json(result.pop("query_json"), {})
        return result

    def recent_sessions(self, limit: int = 3) -> list[dict[str, Any]]:
        with self.database.engine.connect() as conn:
            rows = conn.execute(
                text("SELECT * FROM browse_sessions WHERE status='active' ORDER BY updated_at DESC LIMIT :limit"),
                {"limit": max(1, min(limit, 20))},
            ).mappings()
            return [self._session_result(row) for row in rows]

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
