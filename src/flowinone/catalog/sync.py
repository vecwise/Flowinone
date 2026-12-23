"""Project source-owned records into the shared Catalog."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import time
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence
from urllib.parse import quote

from sqlalchemy import text

from src.flowinone import config
from src.file_handler.chrome_bookmarks import iter_chrome_bookmark_records
from src.file_handler.item_db import fetch_items
from src.file_handler.local_changes import validate_paths
from src.file_handler.media_cache import lookup_thumbnail_for_bookmark
from src.flowinone.resource_library.canonical import normalize_resource_url
from src.flowinone.resource_library.database import ResourceDatabase
from src.flowinone.identifiers import new_id, utc_now_text
from src.flowinone.bookmarks.auto_tags import refresh_bookmark_tags

from .browse import CatalogService
from .eagle_sync import EagleSyncMixin
from .eagle_library import EagleLibraryError
from .fts import CatalogSearchIndex
from .locking import database_is_locked
from .mode_compat import LEGACY_MODES
from .query import CATALOG_SOURCES, _normalize_tag
from src.flowinone.bookmarks.identity import reconcile_bound_bookmarks, registry_exists

LOGGER = logging.getLogger(__name__)
CATALOG_LOCK_MAX_RETRIES = 3
CATALOG_LOCK_RETRY_BASE_DELAY = 0.1
CATALOG_LOCK_RETRY_MAX_DELAY = 1.0


class CatalogSyncService(EagleSyncMixin):
    """Incrementally project source-owned records into the shared Catalog."""

    def __init__(
        self,
        database: ResourceDatabase,
        *,
        lock_max_retries: int = CATALOG_LOCK_MAX_RETRIES,
        lock_retry_base_delay: float = CATALOG_LOCK_RETRY_BASE_DELAY,
        sleep: Callable[[float], None] | None = None,
        thumbnail_store=None,
    ):
        self.database = database
        self.lock_max_retries = max(0, int(lock_max_retries))
        self.lock_retry_base_delay = max(0.0, float(lock_retry_base_delay))
        self._sleep = sleep or time.sleep
        self.thumbnail_store = thumbnail_store
        self._bookmark_cache_delta = None

    @staticmethod
    def _url_identity(url: str) -> tuple[str, str]:
        canonical = normalize_resource_url(url)
        return f"url:{hashlib.sha256(canonical.encode()).hexdigest()}", canonical

    def _upsert(
        self,
        conn,
        *,
        identity_key: str,
        source_kind: str,
        source_key: str,
        item_type: str,
        title: str,
        description: str = "",
        thumbnail_ref: str = "",
        detail_uri: str = "",
        original_url: str = "",
        source_path: str = "",
        tags: Sequence[tuple[str, str]] = (),
        captured_at: str = "",
        source_updated_at: str = "",
        duration_seconds: float | None = None,
        metadata: dict[str, Any] | None = None,
        extracted_text: str = "",
        content_fingerprint: str = "",
        prefer: bool = False,
        seen_at: str = "",
        eagle_refresh: dict[str, Any] | None = None,
    ) -> str:
        now = utc_now_text()
        seen_at = seen_at or now
        raw_mode = str((metadata or {}).get('browse_mode', '')).lower()
        if raw_mode in LEGACY_MODES:
            metadata = {**metadata, 'browse_mode': LEGACY_MODES[raw_mode]}
        observation = conn.info.get("catalog_sync_seen")
        if observation is not None and observation[0] == source_kind:
            observation[1].add(source_key)
        item = conn.execute(
            text("SELECT * FROM catalog_items WHERE identity_key=:key"), {"key": identity_key}
        ).mappings().first()
        if item is None:
            item_id = new_id()
            conn.execute(
                text(
                    """
                    INSERT INTO catalog_items(
                        id, identity_key, item_type, title, description, thumbnail_ref,
                        primary_detail_uri, original_url, duration_seconds, captured_at,
                        source_updated_at, indexed_at, availability, metadata_json,
                        content_fingerprint, is_deleted
                    ) VALUES (
                        :id, :identity_key, :item_type, :title, :description, :thumbnail,
                        :detail_uri, :original_url, :duration, :captured_at,
                        :updated_at, :indexed_at, 'available', :metadata,
                        :fingerprint, 0
                    )
                    """
                ),
                {
                    "id": item_id,
                    "identity_key": identity_key,
                    "item_type": item_type or "unknown",
                    "title": title or "Untitled",
                    "description": (description or None) if eagle_refresh is None else None,
                    "thumbnail": thumbnail_ref or None,
                    "detail_uri": detail_uri or None,
                    "original_url": original_url or None,
                    "duration": duration_seconds,
                    "captured_at": captured_at or now,
                    "updated_at": source_updated_at or now,
                    "indexed_at": now,
                    "metadata": json.dumps(metadata or {}, ensure_ascii=False),
                    "fingerprint": content_fingerprint or None,
                },
            )
        else:
            item_id = item["id"]
            refreshing = eagle_refresh is not None
            next_title = item["title"]
            next_description = item["description"]
            next_detail = item["primary_detail_uri"]
            next_url = item["original_url"]
            if not refreshing:
                if prefer or item["title"] == "":
                    next_title = title or "Untitled"
                next_description = (description or None) if prefer else description or item["description"]
            if prefer or next_detail is None:
                next_detail = detail_uri or next_detail
            if prefer and not refreshing or next_url is None:
                next_url = original_url or next_url
            values = {
                "title": next_title,
                "item_type": (item_type or "unknown") if prefer else item["item_type"],
                "description": next_description,
                "thumbnail_ref": thumbnail_ref or item["thumbnail_ref"],
                "primary_detail_uri": next_detail,
                "original_url": next_url,
                "duration_seconds": duration_seconds if duration_seconds is not None else item["duration_seconds"],
                "captured_at": captured_at or item["captured_at"],
                "source_updated_at": source_updated_at or item["source_updated_at"],
                "availability": "available",
                "is_deleted": 0,
                "metadata_json": json.dumps(metadata or {}, ensure_ascii=False) if prefer else item["metadata_json"],
                "content_fingerprint": content_fingerprint or item["content_fingerprint"],
            }
            if any(item[field] != value for field, value in values.items()):
                assignments = ", ".join(f"{field}=:{field}" for field in values)
                conn.execute(text(f"UPDATE catalog_items SET {assignments}, indexed_at=:now WHERE id=:id"),
                             {**values, "id": item_id, "now": now})
        conn.execute(
            text(
                """
                INSERT INTO catalog_origins(
                    id,catalog_item_id,source_kind,source_key,detail_uri,original_url,
                    source_path,metadata_json,last_seen_at,stale
                ) VALUES (:id,:item,:source,:key,:detail,:url,:path,:metadata,:seen,0)
                ON CONFLICT(source_kind,source_key) DO UPDATE SET
                    catalog_item_id=excluded.catalog_item_id, detail_uri=excluded.detail_uri,
                    original_url=CASE WHEN :refresh=1 THEN COALESCE(catalog_origins.original_url,excluded.original_url)
                        ELSE excluded.original_url END, source_path=excluded.source_path,
                    metadata_json=excluded.metadata_json,last_seen_at=excluded.last_seen_at,stale=0
                WHERE catalog_origins.catalog_item_id IS NOT excluded.catalog_item_id
                   OR catalog_origins.detail_uri IS NOT excluded.detail_uri
                   OR catalog_origins.original_url IS NOT CASE WHEN :refresh=1
                        THEN COALESCE(catalog_origins.original_url,excluded.original_url) ELSE excluded.original_url END
                   OR catalog_origins.source_path IS NOT excluded.source_path
                   OR catalog_origins.metadata_json IS NOT excluded.metadata_json
                   OR catalog_origins.stale IS NOT 0
                   OR (:source='eagle' AND catalog_origins.last_seen_at IS NOT excluded.last_seen_at)
                """
            ),
            {
                "id": new_id(), "item": item_id, "source": source_kind, "key": source_key,
                "detail": detail_uri or None, "url": original_url or None,
                "path": source_path or None, "metadata": json.dumps(metadata or {}, ensure_ascii=False),
                "seen": seen_at, "refresh": int(eagle_refresh is not None),
            },
        )
        from .web_metrics import bind_origin
        origin_id = conn.execute(text('SELECT id FROM catalog_origins WHERE source_kind=:source AND source_key=:key'),
                                 {'source': source_kind, 'key': source_key}).scalar_one()
        source_video = (eagle_refresh is not None and eagle_refresh.get("mediaType") == "video"
                        and eagle_refresh.get("sourceStatus") != "http_404")
        if eagle_refresh is None or source_video:
            bind_origin(conn, origin_id, description, original_url)
        if eagle_refresh is not None:
            from .classification import EAGLE_REFRESH_PREFIX, import_eagle_refresh
            import_eagle_refresh(conn, item_id, source=EAGLE_REFRESH_PREFIX + source_key,
                                 description=description, url=original_url, data=eagle_refresh, refresh_index=False)
            if item is not None or not source_video:
                tags = ()
        for raw_tag, tag_source in tags:
            normalized = _normalize_tag(raw_tag)
            if not normalized:
                continue
            tag_id = conn.execute(
                text("SELECT id FROM catalog_tags WHERE normalized_name=:name"), {"name": normalized}
            ).scalar_one_or_none()
            if tag_id is None:
                tag_id = new_id()
                conn.execute(
                    text("INSERT INTO catalog_tags(id,name,normalized_name,created_at) VALUES(:id,:name,:normalized,:created)"),
                    {"id": tag_id, "name": str(raw_tag).strip()[:160], "normalized": normalized, "created": now},
                )
            conn.execute(
                text(
                    "INSERT OR IGNORE INTO catalog_item_tags(catalog_item_id,tag_id,source,created_at) VALUES(:item,:tag,:source,:created)"
                ),
                {"item": item_id, "tag": tag_id, "source": tag_source[:24], "created": now},
            )
        tag_text = " ".join(
            conn.execute(
                text("SELECT t.name FROM catalog_tags t JOIN catalog_item_tags it ON it.tag_id=t.id WHERE it.catalog_item_id=:id"),
                {"id": item_id},
            ).scalars()
        )
        search_index = CatalogSearchIndex(conn)
        previous = search_index.get(item_id)
        existing_fts = (previous or {}).get("extracted_text") or ""
        stored = conn.execute(text("SELECT title,description FROM catalog_items WHERE id=:id"), {"id": item_id}).mappings().one()
        merged_text = extracted_text or existing_fts
        if extracted_text and existing_fts and extracted_text not in existing_fts:
            merged_text = f"{existing_fts}\n{extracted_text}"
        search_index.replace(item_id, previous=previous, title=stored["title"], description=stored["description"],
                             tags=tag_text, extracted_text=merged_text[:500_000])
        if source_kind == 'eagle' and eagle_refresh is None:
            from .classification import import_metadata
            import_metadata(conn, item_id, source='eagle:' + source_key,
                            description=description or '', url=original_url or '',
                            tags=[tag for tag, tag_source in tags if tag_source == 'eagle'])
        return item_id

    def _sync_resources(self, conn, resource_id: str | None = None) -> int:
        where = "WHERE r.id=:resource_id" if resource_id else ""
        rows = conn.execute(
            text(
                f"""
                SELECT r.*, GROUP_CONCAT(DISTINCT CASE WHEN rt.source!='chrome_folder' THEN t.name END) AS tag_names,
                       EXISTS (SELECT 1 FROM resource_origins ro WHERE ro.resource_id=r.id
                               AND ro.source IN ('chrome_json','chrome_html')) AS from_bookmarks,
                       (SELECT rc.content_path FROM resource_contents rc
                        WHERE rc.resource_id=r.id AND rc.content_type IN ('article_text','pdf_text','video_transcript','social_post_text')
                        ORDER BY rc.created_at DESC LIMIT 1) AS latest_content_path
                FROM resources r
                LEFT JOIN resource_tags rt ON rt.resource_id=r.id
                LEFT JOIN tags t ON t.id=rt.tag_id
                {where}
                GROUP BY r.id
                """
            ),
            {"resource_id": resource_id} if resource_id else {},
        ).mappings()
        count = 0
        imported_bookmarks = set()
        bound_resources = {}
        if registry_exists(conn):
            bindings = (
                "SELECT b.resource_id,b.canonical_url,i.identity_key FROM bookmark_bindings b "
                "JOIN catalog_items i ON i.id=b.catalog_item_id"
            )
            if resource_id:
                bindings += " WHERE b.resource_id=:resource_id"
            bound_resources = {
                row["resource_id"]: row
                for row in conn.execute(text(bindings), {"resource_id": resource_id}).mappings()
            }
        for row in rows:
            identity, canonical = self._url_identity(row["canonical_url"])
            # Bound Resources and their Catalog rows move together. A stale
            # enrichment result must never create a second URL projection.
            bound = bound_resources.get(row["id"])
            if bound and (canonical != bound["canonical_url"] or identity != bound["identity_key"]):
                raise ValueError("Bound resource URL must be reconciled through its bookmark identity")
            tags = [(tag, "resource") for tag in str(row["tag_names"] or "").split(",") if tag]
            extracted = ""
            if row["latest_content_path"]:
                try:
                    extracted = Path(str(row["latest_content_path"])).read_text(encoding="utf-8")[:500_000]
                except OSError:
                    extracted = ""
            item_id = self._upsert(
                conn, identity_key=identity, source_kind="resources", source_key=row["id"],
                item_type=row["source_type"], title=row["title"] or canonical,
                description=row["summary_one_line"] or row["description"] or "",
                detail_uri=f"/resources/{row['id']}/", original_url=canonical,
                tags=tags, captured_at=row["captured_at"],
                metadata={},
                extracted_text="\n".join(filter(None, (row["summary_short"], row["why_this_matters"], extracted))),
                content_fingerprint=row["content_hash"] or "", prefer=True,
            )
            if row["from_bookmarks"]:
                imported_bookmarks.add(item_id)
            count += 1
        refresh_bookmark_tags(conn, imported_bookmarks)
        return count

    def sync_resource(self, resource_id: str) -> int:
        with self.database.write_transaction() as conn:
            conn.exec_driver_sql("BEGIN IMMEDIATE")
            native = conn.connection.driver_connection
            before = native.total_changes
            count = self._sync_resources(conn, resource_id)
            if native.total_changes != before:
                CatalogService.mark_browse_data_changed(self.database, connection=conn)
        return count

    def _sync_bookmarks(self, conn) -> int:
        from src.file_handler.chrome_bookmarks import CHROME_BOOKMARK_PATH
        from src.flowinone.bookmarks.mirror import mirror_source, reconcile_mirror

        source = mirror_source(conn, CHROME_BOOKMARK_PATH)
        if source is not None:
            records = ()
            reconciled = reconcile_mirror(conn, None, source)
        else:
            records = list(iter_chrome_bookmark_records())
            source_path = next((str(r["source_path"]) for r in records if r.get("source_path")),
                               CHROME_BOOKMARK_PATH)
            conn.exec_driver_sql("UPDATE catalog_origins SET stale=1 WHERE source_kind='bookmarks'")
            reconciled = reconcile_bound_bookmarks(conn, records, source_path)
        self._bookmark_identity_counts = {
            "identity_matched": reconciled["matched"],
            "identity_conflicts": reconciled["conflicts"],
            "identity_excluded": len(reconciled["handled"]) - reconciled["matched"] - reconciled["conflicts"],
            **{key: reconciled[key] for key in (
                'nodes', 'new_bindings', 'deleted_bindings', 'deleted_catalog',
                'deleted_resources', 'data_changed', 'snapshot_reused', 'snapshot_mtime',
            ) if key in reconciled},
        }
        self._bookmark_cache_delta = reconciled.get('_cache_delta')
        count = reconciled["matched"] + reconciled["conflicts"]
        for index, record in enumerate(records):
            if index in reconciled["handled"]:
                continue
            url = str(record.get("url") or "")
            if not url:
                continue
            try:
                identity, canonical = self._url_identity(url)
            except ValueError:
                # Chrome can contain chrome://, javascript:, extension, or local
                # entries. They remain in Chrome but are not safe Catalog links.
                continue
            folder = str(record.get("folder_path") or "")
            description = str(record.get("description") or "")
            thumbnail = lookup_thumbnail_for_bookmark(url, str(record.get("title") or canonical), {"folder_path": folder})
            self._upsert(
                conn, identity_key=identity, source_kind="bookmarks", source_key=f"{url}\n{folder}",
                item_type="bookmark", title=str(record.get("title") or canonical),
                description=description, thumbnail_ref=str(thumbnail.route or ""), original_url=canonical, detail_uri=canonical,
                captured_at=str(record.get("date_added") or ""),
                metadata={"folder_path": folder, "bookmark_title": str(record.get("title") or canonical),
                          "thumbnail_ref": thumbnail.route or "", "thumbnail_sub_type": thumbnail.sub_type},
            )
            count += 1
        if "nodes" not in reconciled:
            refresh_bookmark_tags(conn, backfill_if_needed=True)
        return count

    def _sync_local(self, conn) -> int:
        offset = count = 0
        while offset < 100_000:
            payload = fetch_items(limit=1000, offset=offset)
            rows = payload.get("items") or []
            if not rows:
                break
            count += self._sync_local_rows(conn, rows)
            offset += len(rows)
            if offset >= int(payload.get("total") or 0):
                break
        return count

    def _sync_local_rows(self, conn, rows) -> int:
        count = 0
        internal_root = Path(config.DB_route_internal).expanduser().resolve() if config.DB_route_internal else None
        external_root = Path(config.DB_route_external).expanduser().resolve() if config.DB_route_external else None
        for row in rows:
            if row.get("item_type") not in {"image", "video"}:
                continue
            relative = str(row.get("relative_path") or "")
            item_path = Path(str(row.get("absolute_path") or row.get("library_root") or "")).expanduser().resolve()
            source = "internal" if internal_root and internal_root != external_root and item_path.is_relative_to(internal_root) else "external"
            detail = f"/{row['item_type']}/{quote(relative, safe='/')}?src={source}"
            fingerprint = str(row.get("content_fingerprint") or "")
            portable_uid = str(row.get("portable_uid") or "")
            metadata_source = "sidecar" if row.get("sidecar_updated_at") else "folder"
            self._upsert(
                conn, identity_key=f"local:{portable_uid or fingerprint or row['item_id']}", source_kind="local",
                source_key=str(row["item_id"]), item_type=str(row["item_type"]),
                title=str(row.get("name") or "Untitled"), description=str(row.get("annotation") or ""), thumbnail_ref=str(row.get("thumbnail_route") or ""),
                detail_uri=detail, source_path=relative,
                original_url=str(row.get("source_url") or "") if row["item_type"] == "video" else "",
                tags=[(tag, metadata_source) for tag in row.get("tags") or []], captured_at=str(row.get("updated_at") or ""),
                metadata={"ext": row.get("ext"), "size_bytes": row.get("size_bytes"), "portable_uid": portable_uid or None, "metadata_provenance": metadata_source}, content_fingerprint=fingerprint,
            )
            count += 1
        return count

    def _project_local_delta(self, conn, root: str, paths: dict[str, bool]) -> int:
        from src.file_handler.item_db import read_item_changes

        previous_keys = set()
        for path, recursive in paths.items():
            select = ("SELECT source_key FROM catalog_origins INDEXED BY idx_catalog_origins_local_path "
                      "WHERE source_kind='local' AND ")
            query = select + "source_path=:path"
            if recursive:
                query += " UNION ALL " + select + "source_path>=:start AND source_path<:end"
            previous_keys.update(conn.execute(
                text(query), {"path": path, "start": path + "/", "end": path + "0"},
            ).scalars())
        rows, known_keys = read_item_changes(root, paths, previous_keys)
        missing = sorted(previous_keys - known_keys)
        if missing:
            conn.execute(
                text("UPDATE catalog_origins SET stale=1 WHERE source_kind='local' AND source_key=:key AND stale=0"),
                [{"key": key} for key in missing],
            )
        self._sync_local_rows(conn, rows)
        return int(conn.execute(text(
            "SELECT COUNT(*) FROM catalog_origins WHERE source_kind='local' AND stale=0"
        )).scalar_one())

    _database_is_locked = staticmethod(database_is_locked)

    def _retry_delay(self, retry_number: int) -> float:
        return min(
            self.lock_retry_base_delay * (2 ** max(0, retry_number - 1)),
            CATALOG_LOCK_RETRY_MAX_DELAY,
        )

    def _publish_status(self, source: str, status: str, **details: Any) -> None:
        self.database.set_catalog_sync_status(
            source,
            status=status,
            **details,
        )

    def _record_failure(
        self,
        source: str,
        previous_count: int,
        error: Exception,
        now: str,
    ) -> bool:
        """Persist a non-lock source error without ever replacing that error."""
        for attempt in range(1, self.lock_max_retries + 2):
            try:
                with self.database.write_transaction() as conn:
                    conn.execute(
                        text(
                            "INSERT INTO catalog_sync_state(source_kind,status,item_count,error_message,synced_at) "
                            "VALUES(:source,'failed',:count,:error,:now) "
                            "ON CONFLICT(source_kind) DO UPDATE SET status='failed',item_count=:count,error_message=:error,synced_at=:now"
                        ),
                        {
                            "source": source,
                            "count": previous_count,
                            "error": str(error)[:2000],
                            "now": now,
                        },
                    )
                return True
            except Exception as record_exc:
                can_retry = (
                    self._database_is_locked(record_exc)
                    and attempt <= self.lock_max_retries
                )
                if can_retry:
                    self._sleep(self._retry_delay(attempt))
                    continue
                LOGGER.warning(
                    "Unable to record failed Catalog sync for %s",
                    source,
                    exc_info=True,
                )
                return False
        return False

    def _sync_selected(
        self,
        selected: Sequence[str],
        *,
        full_rescan: bool = False,
        local_delta: dict | None = None,
    ) -> dict[str, dict[str, Any]]:
        result: dict[str, dict[str, Any]] = {}
        loaders = {
            "resources": self._sync_resources,
            "bookmarks": self._sync_bookmarks,
            "local": self._sync_local,
        }
        for source in selected:
            max_attempts = self.lock_max_retries + 1
            previous_count = 0
            force_eagle_full = full_rescan
            self._publish_status(
                source,
                "syncing",
                attempt=1,
                max_attempts=max_attempts,
                retry_count=0,
                error=None,
            )
            for attempt in range(1, max_attempts + 1):
                try:
                    with self.database.engine.connect() as conn:
                        previous_count = int(conn.execute(text("""
                            SELECT item_count FROM catalog_sync_state WHERE source_kind=:source
                        """), {"source": source}).scalar_one_or_none() or 0)
                    eagle_details: dict[str, Any] = {}
                    projection_details = {}
                    if source == "eagle":
                        eagle_details = self._sync_eagle(
                            full_rescan=force_eagle_full,
                            attempt=attempt,
                            max_attempts=max_attempts,
                        )
                        count = int(eagle_details["count"])
                        now = str(eagle_details["synced_at"])
                    else:
                        now = utc_now_text()
                        with self.database.write_transaction() as conn:
                            conn.exec_driver_sql("BEGIN IMMEDIATE")
                            native = conn.connection.driver_connection
                            before = native.total_changes
                            if source == "local" and local_delta is not None:
                                # Serialize Catalog projections before reading the latest item index.
                                count = self._project_local_delta(conn, **local_delta)
                            elif source in {"local", "resources"}:
                                seen = set()
                                # Track observation separately from stale so unchanged rows stay untouched.
                                conn.info["catalog_sync_seen"] = (source, seen)
                                try:
                                    count = loaders[source](conn)
                                finally:
                                    conn.info.pop("catalog_sync_seen", None)
                                conn.execute(text("""
                                    UPDATE catalog_origins SET stale=1
                                    WHERE source_kind=:source AND stale=0
                                      AND source_key NOT IN (SELECT value FROM json_each(:seen))
                                """), {"source": source, "seen": json.dumps(sorted(seen))})
                            else:
                                self._bookmark_identity_counts = {}
                                self._bookmark_cache_delta = None
                                conn.info["force_chrome_mirror"] = full_rescan
                                try:
                                    count = loaders[source](conn)
                                finally:
                                    conn.info.pop("force_chrome_mirror", None)
                                if self._bookmark_identity_counts.get("data_changed"):
                                    # Publish the mirror and its revision in one transaction.
                                    CatalogService.mark_browse_data_changed(self.database, connection=conn)
                            if source in {"local", "resources"}:
                                projection_details["data_changed"] = native.total_changes != before
                            reused = source == "bookmarks" and self._bookmark_identity_counts.get("snapshot_reused", False)
                            mtime = self._bookmark_identity_counts.pop("snapshot_mtime", None) if reused else None
                            # A timestamp-only file change can refresh source health without invalidating the index.
                            status_at = conn.execute(text("""
                                INSERT INTO catalog_sync_state(source_kind,status,item_count,synced_at)
                                VALUES(:source,'complete',:count,:now)
                                ON CONFLICT(source_kind) DO UPDATE SET
                                    status='complete',item_count=:count,error_message=NULL,synced_at=:now
                                WHERE NOT :reused OR status!='complete' OR item_count IS NOT :count
                                  OR unixepoch(synced_at) + 1 < :mtime
                                RETURNING synced_at
                            """), {"source": source, "count": count, "now": now,
                                   "reused": reused, "mtime": mtime}).scalar_one_or_none()
                            if status_at is None:
                                status_at = conn.execute(text("""
                                    SELECT synced_at FROM catalog_sync_state WHERE source_kind=:source
                                """), {"source": source}).scalar_one()
                            now = status_at
                    completed = {
                        "status": "complete",
                        "count": count,
                        "item_count": count,
                        "attempts": attempt,
                        "max_attempts": max_attempts,
                        "retry_count": attempt - 1,
                        "error": None,
                        "synced_at": now,
                        **projection_details,
                        **{
                            key: value
                            for key, value in eagle_details.items()
                            if key not in {"count", "synced_at"}
                        },
                    }
                    if source == "bookmarks":
                        completed.update(getattr(self, "_bookmark_identity_counts", {}))
                    self._publish_status(source, **completed)
                    result[source] = {
                        key: value
                        for key, value in completed.items()
                        if key != "item_count"
                    }
                    break
                except Exception as exc:
                    locked = self._database_is_locked(exc)
                    if locked and attempt < max_attempts:
                        retry_number = attempt
                        delay = self._retry_delay(retry_number)
                        progress = self.database.catalog_sync_status().get(source, {})
                        if source == "eagle" and force_eagle_full:
                            force_eagle_full = not bool(progress.get("full_rescan"))
                        self._publish_status(
                            source,
                            "retrying",
                            attempt=attempt,
                            next_attempt=attempt + 1,
                            max_attempts=max_attempts,
                            retry_count=retry_number,
                            retry_in_seconds=delay,
                            error=str(exc),
                            **{
                                key: progress[key]
                                for key in (
                                    "processed",
                                    "total",
                                    "changed",
                                    "skipped",
                                    "resumed",
                                    "full_rescan",
                                )
                                if key in progress
                            },
                        )
                        self._sleep(delay)
                        continue

                    now = utc_now_text()
                    recorded = False
                    if not locked and not isinstance(exc, EagleLibraryError):
                        recorded = self._record_failure(
                            source,
                            previous_count,
                            exc,
                            now,
                        )
                    progress = self.database.catalog_sync_status().get(source, {})
                    failed = {
                        "status": "failed",
                        "attempts": attempt,
                        "max_attempts": max_attempts,
                        "retry_count": attempt - 1,
                        "error": str(exc),
                        "locked": locked,
                        "recorded": recorded,
                        "synced_at": now,
                        **{
                            key: progress[key]
                            for key in (
                                "processed",
                                "total",
                                "changed",
                                "skipped",
                                "resumed",
                                "full_rescan",
                            )
                            if key in progress
                        },
                    }
                    self._publish_status(source, **failed)
                    result[source] = failed
                    break
        return result

    def refresh_sources(self, sources=CATALOG_SOURCES, *, refresh_local_index=False,
                        local_base=None, full_rescan=False, local_delta=None):
        """Optionally scan Local first, then project through the usual sync path.

        An incomplete scan must not publish a partial index as a successful
        refresh. Web, CLI and watcher jobs share this ordering and failure rule.
        """
        selected = tuple(sources)
        index = None
        if local_delta is not None:
            from src.file_handler.item_db import DB_route_external

            configured = os.path.abspath(os.path.expanduser(DB_route_external)) if DB_route_external else None
            if ("local" not in selected or not refresh_local_index or local_base or full_rescan
                    or not configured or local_delta.get("root") != configured):
                raise ValueError("The Local event batch does not match the configured indexed root")
            local_delta = {"root": configured, "paths": validate_paths(local_delta.get("paths"))}
        with self.database.catalog_sync():
            if refresh_local_index and "local" in selected:
                from src.file_handler.item_db import update_item_database, update_item_paths

                if local_delta is not None:
                    index = update_item_paths(**local_delta)
                elif full_rescan:
                    index = update_item_database(local_base, refresh_existing=True)
                else:
                    index = update_item_database(local_base) if local_base else update_item_database()
                if index.get("errors"):
                    return {"local": {"status": "failed", "index": index,
                                      "error": "; ".join(error for _path, error in index["errors"])}}
            options = {} if local_delta is None else {"local_delta": local_delta}
            result = self.sync(selected, full_rescan=full_rescan, **options)
        if index is not None and "local" in result:
            result["local"]["index"] = index
        return result

    def sync(
        self,
        sources: Iterable[str] = CATALOG_SOURCES,
        *,
        full_rescan: bool = False,
        local_delta: dict | None = None,
    ) -> dict[str, dict[str, Any]]:
        """Synchronize sources without allowing overlapping full projections."""
        selected = tuple(source for source in sources if source in CATALOG_SOURCES)
        with self.database.catalog_sync():
            result = self._sync_selected(selected, full_rescan=full_rescan, local_delta=local_delta)
            if result.get('bookmarks',{}).get('status') == 'complete':
                from src.flowinone.bookmarks.mirror import maintain_mirror_cache
                bookmarks = result['bookmarks']
                cleanup = maintain_mirror_cache(self.database,store=self.thumbnail_store,
                    deleted_content=bool(bookmarks.get('deleted_catalog') or bookmarks.get('deleted_resources')),
                    reuse_snapshot=bool(bookmarks.get('snapshot_reused')) or bookmarks.get('data_changed') is False,
                    delta=self._bookmark_cache_delta)
                if cleanup:
                    result['bookmarks']['cache_cleanup'] = cleanup
        if self._browse_data_may_have_changed(result):
            # A failed incremental source can already have committed a page, so
            # invalidate non-lock failures as well as fully successful results.
            # Do not attempt another write after a final SQLite lock failure.
            CatalogService.mark_browse_data_changed(self.database)
        self._schedule_face_index(result)
        return result

    def sync_if_empty(self, sources: Iterable[str] = CATALOG_SOURCES) -> dict[str, dict[str, Any]]:
        """Run the initial projection once when concurrent pages open together."""
        selected = tuple(source for source in sources if source in CATALOG_SOURCES)
        with self.database.catalog_sync():
            with self.database.engine.connect() as conn:
                populated = bool(
                    conn.execute(
                        text("SELECT 1 FROM catalog_items WHERE is_deleted=0 LIMIT 1")
                    ).first()
                )
            if populated:
                return {}
            result = self._sync_selected(selected)
        if self._browse_data_may_have_changed(result):
            CatalogService.mark_browse_data_changed(self.database)
        self._schedule_face_index(result)
        return result

    def _schedule_face_index(self, result):
        if result.get("eagle", {}).get("status") == "complete":
            from .face_jobs import enqueue
            from .person_registry import refresh
            with self.database.write_transaction() as conn:
                refresh(conn)
            try:
                enqueue(self.database)
            except Exception:
                logging.getLogger(__name__).exception("Unable to schedule face indexing")

    @staticmethod
    def _browse_data_may_have_changed(result: dict[str, dict[str, Any]]) -> bool:
        return any(
            state.get("data_changed", True) and (
                state.get("status") == "complete" or not state.get("locked", False)
            ) and not (source == "bookmarks" and "data_changed" in state)
            for source, state in result.items()
        )
