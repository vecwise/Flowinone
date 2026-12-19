"""Checkpointed Eagle projection, isolated from other Catalog sources."""

from __future__ import annotations

import hashlib
import json
from typing import Any, Sequence
from urllib.parse import quote

from sqlalchemy import text

from src.file_handler.eagle_integration import get_eagle_catalog_page, get_eagle_catalog_source, get_eagle_catalog_folders
from src.flowinone.identifiers import new_id, utc_now_text

from .query import _json
from .eagle_library import EagleLibraryService, cover_signature, snapshot_key
from .albums import sync_albums
from .classification import EAGLE_REFRESH_PREFIX, eagle_refresh_data, import_eagle_refresh
from .video_cast import restore_cast, split_cast_note
from .user_state import write_user_action

EAGLE_SYNC_CURSOR_VERSION = 1
EAGLE_SYNC_FINGERPRINT_VERSION = 5
EAGLE_SYNC_PAGE_SIZE = 500


def _import_five_star_favorites(conn, now: str) -> int:
    """Include unchanged and resumed pages, respecting all past manual removals."""
    ids = conn.execute(text("""
        SELECT DISTINCT o.catalog_item_id
        FROM catalog_origins o
        JOIN catalog_items i ON i.id=o.catalog_item_id
        LEFT JOIN item_user_state u ON u.catalog_item_id=i.id
        WHERE o.source_kind='eagle' AND o.stale=0 AND i.is_deleted=0
          AND i.item_type IN ('image','video')
          AND json_extract(o.metadata_json,'$.star') IN (5,'5')
          AND COALESCE(u.favorite,0)=0
          AND NOT EXISTS (
              SELECT 1 FROM catalog_events e
              WHERE e.catalog_item_id=i.id AND e.event_type='unfavorite'
          )
    """)).scalars().all()
    for item_id in ids:
        write_user_action(conn, item_id, "favorite", now=now, metadata={"source": "eagle_five_star"})
    return len(ids)


class EagleSyncMixin:
    """Eagle-specific operations used by CatalogSyncService."""

    @staticmethod
    def _eagle_source_tokens(source: dict[str, Any]) -> tuple[str, str]:
        identity = str(source.get("identity") or "")
        if not identity:
            raise ValueError("Eagle catalog source identity is missing")
        signature = hashlib.sha256(identity.encode()).hexdigest()
        version = str(source.get("version") or "")
        snapshot = (
            hashlib.sha256(f"{identity}\0{version}".encode()).hexdigest()
            if version
            else ""
        )
        return signature, snapshot

    @staticmethod
    def _eagle_item_fingerprint(row: dict[str, Any]) -> str:
        payload = {
            "id": str(row.get("id") or ""),
            "name": str(row.get("name") or ""),
            "ext": str(row.get("ext") or "").lower(),
            "media_type": str(row.get("media_type") or ""),
            "original_url": str(row.get("original_url") or ""),
            "description": str(row.get("description") or ""),
            "star": row.get("star"),
            "captured_at": str(row.get("captured_at") or ""),
            "modified_at": str(row.get("modified_at") or ""),
            "tags": sorted(str(tag) for tag in row.get("tags") or []),
            "folders": sorted(str(folder) for folder in row.get("folders") or []),
        }
        return hashlib.sha256(
            json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()

    @classmethod
    def _eagle_page_digest(cls, items: Sequence[dict[str, Any]]) -> str:
        payload = [
            (str(row.get("id") or ""), cls._eagle_item_fingerprint(row))
            for row in items
        ]
        return hashlib.sha256(
            json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode()
        ).hexdigest()

    @staticmethod
    def _write_eagle_cursor(
        conn,
        *,
        cursor: dict[str, Any],
        source_signature: str,
        item_count: int,
        synced_at: str,
    ) -> None:
        conn.execute(
            text(
                """
                INSERT INTO catalog_sync_state(
                    source_kind,source_signature,status,item_count,error_message,
                    synced_at,cursor_version,cursor_json
                ) VALUES(
                    'eagle',:signature,'syncing',:count,NULL,:synced_at,
                    :cursor_version,:cursor_json
                )
                ON CONFLICT(source_kind) DO UPDATE SET
                    source_signature=excluded.source_signature,
                    status='syncing',error_message=NULL,synced_at=excluded.synced_at,
                    cursor_version=excluded.cursor_version,cursor_json=excluded.cursor_json
                """
            ),
            {
                "signature": source_signature,
                "count": item_count,
                "synced_at": synced_at,
                "cursor_version": EAGLE_SYNC_CURSOR_VERSION,
                "cursor_json": json.dumps(cursor, sort_keys=True, separators=(",", ":")),
            },
        )

    def _new_eagle_cursor(
        self,
        *,
        mode: str,
        source_snapshot: str,
    ) -> dict[str, Any]:
        return {
            "mode": mode,
            "scan_id": f"{utc_now_text()}:{new_id()}",
            "source_snapshot": source_snapshot,
            "next_offset": 0,
            "total": None,
            "changed": 0,
            "skipped": 0,
            "last_page_offset": None,
            "last_page_digest": None,
        }

    @staticmethod
    def _validated_eagle_cursor(candidate: Any) -> dict[str, Any]:
        if not isinstance(candidate, dict):
            raise ValueError("Eagle sync cursor must be an object")
        if candidate.get("mode") not in {"incremental", "full"}:
            raise ValueError("Eagle sync cursor mode is invalid")
        if not str(candidate.get("scan_id") or ""):
            raise ValueError("Eagle sync cursor scan id is missing")
        next_offset = int(candidate.get("next_offset") or 0)
        changed = int(candidate.get("changed") or 0)
        skipped = int(candidate.get("skipped") or 0)
        if min(next_offset, changed, skipped) < 0:
            raise ValueError("Eagle sync cursor contains a negative counter")
        total_value = candidate.get("total")
        total = None if total_value is None else int(total_value)
        if total is not None and (total < 0 or next_offset > total):
            raise ValueError("Eagle sync cursor total is invalid")
        if next_offset and (
            candidate.get("last_page_offset") is None
            or not str(candidate.get("last_page_digest") or "")
        ):
            raise ValueError("Eagle sync cursor anchor is missing")
        last_page_offset = candidate.get("last_page_offset")
        if last_page_offset is not None and not (
            0 <= int(last_page_offset) < max(1, next_offset)
        ):
            raise ValueError("Eagle sync cursor anchor offset is invalid")
        return {
            **candidate,
            "next_offset": next_offset,
            "total": total,
            "changed": changed,
            "skipped": skipped,
            "last_page_offset": (
                int(last_page_offset) if last_page_offset is not None else None
            ),
        }

    def _sync_eagle(
        self,
        *,
        full_rescan: bool = False,
        attempt: int = 1,
        max_attempts: int = 1,
    ) -> dict[str, Any]:
        """Checkpoint Eagle pages and only project records whose fingerprint changed."""
        source = get_eagle_catalog_source(force=True)
        library = EagleLibraryService(self.database)
        library.require_source(source)
        source_signature, source_snapshot = self._eagle_source_tokens(source)
        folder_library, folders = get_eagle_catalog_folders(detailed=True)
        if folder_library != source_signature:
            raise RuntimeError("Eagle folder metadata belongs to a different library")
        with self.database.write_transaction() as conn:
            conn.execute(text('''INSERT INTO runtime_state(component,heartbeat_at,metadata_json)
                VALUES('eagle_mode_folders',:now,:snapshot) ON CONFLICT(component) DO UPDATE SET
                heartbeat_at=excluded.heartbeat_at,metadata_json=excluded.metadata_json'''),
                {'now': utc_now_text(), 'snapshot': json.dumps({'library': source_signature, 'folders': folders}, ensure_ascii=False)})
        with self.database.engine.connect() as conn:
            durable = conn.execute(
                text(
                    "SELECT source_signature,status,item_count,cursor_version,cursor_json "
                    "FROM catalog_sync_state WHERE source_kind='eagle'"
                )
            ).mappings().first()
        previous_count = int(durable["item_count"] or 0) if durable else 0
        cursor = None
        invalid_cursor = False
        if durable and durable["cursor_json"] and not full_rescan:
            try:
                candidate = self._validated_eagle_cursor(
                    json.loads(str(durable["cursor_json"]))
                )
                if (
                    int(durable["cursor_version"] or 0) != EAGLE_SYNC_CURSOR_VERSION
                    or durable["source_signature"] != source_signature
                ):
                    raise ValueError("incompatible Eagle sync cursor")
                cursor = candidate
            except (TypeError, ValueError, json.JSONDecodeError):
                invalid_cursor = True

        if cursor is None:
            can_increment = bool(
                durable
                and durable["status"] == "complete"
                and durable["source_signature"] == source_signature
                and not full_rescan
                and not invalid_cursor
            )
            cursor = self._new_eagle_cursor(
                mode="incremental" if can_increment else "full",
                source_snapshot=source_snapshot,
            )
            with self.database.write_transaction() as conn:
                self._write_eagle_cursor(
                    conn,
                    cursor=cursor,
                    source_signature=source_signature,
                    item_count=previous_count,
                    synced_at=utc_now_text(),
                )

        resumed = int(cursor.get("next_offset") or 0) > 0
        if resumed:
            anchor_offset = cursor.get("last_page_offset")
            anchor_digest = cursor.get("last_page_digest")
            snapshot_changed = bool(
                cursor.get("source_snapshot")
                and source_snapshot
                and cursor["source_snapshot"] != source_snapshot
            )
            anchor_valid = anchor_offset is not None and bool(anchor_digest)
            if anchor_valid and not snapshot_changed:
                anchor = get_eagle_catalog_page(
                    offset=int(anchor_offset), limit=EAGLE_SYNC_PAGE_SIZE
                )
                anchor_valid = (
                    int(anchor.total) == int(cursor.get("total") or 0)
                    and self._eagle_page_digest(anchor.items) == anchor_digest
                )
            if snapshot_changed or not anchor_valid:
                cursor = self._new_eagle_cursor(
                    mode=str(cursor.get("mode") or "full"),
                    source_snapshot=source_snapshot,
                )
                resumed = False
                with self.database.write_transaction() as conn:
                    self._write_eagle_cursor(
                        conn,
                        cursor=cursor,
                        source_signature=source_signature,
                        item_count=previous_count,
                        synced_at=utc_now_text(),
                    )

        self._publish_status(
            "eagle",
            "syncing",
            attempt=attempt,
            max_attempts=max_attempts,
            processed=int(cursor.get("next_offset") or 0),
            total=cursor.get("total"),
            changed=int(cursor.get("changed") or 0),
            skipped=int(cursor.get("skipped") or 0),
            resumed=resumed,
            full_rescan=cursor.get("mode") == "full",
            error=None,
        )

        while cursor.get("total") is None or int(cursor["next_offset"]) < int(cursor["total"]):
            library.require_source(get_eagle_catalog_source(force=True))
            offset = int(cursor.get("next_offset") or 0)
            page = get_eagle_catalog_page(offset=offset, limit=EAGLE_SYNC_PAGE_SIZE)
            library.require_source(get_eagle_catalog_source(force=True))
            if int(page.offset) != offset:
                raise RuntimeError(
                    f"Eagle returned offset {page.offset} while {offset} was requested"
                )
            if cursor.get("total") is None:
                cursor["total"] = int(page.total)
            elif int(page.total) != int(cursor["total"]):
                raise RuntimeError(
                    "Eagle library changed during catalog sync; the next run will restart safely"
                )
            if not page.items and offset < int(cursor["total"]):
                raise RuntimeError("Eagle returned an empty page before the catalog scan completed")

            item_ids = [str(row.get("id") or "") for row in page.items if row.get("id")]
            stored: dict[str, dict[str, Any]] = {}
            with self.database.write_transaction() as conn:
                if item_ids:
                    placeholders = ",".join(f":item_{index}" for index in range(len(item_ids)))
                    stored = {
                        str(row["source_key"]): dict(row)
                        for row in conn.execute(
                            text(
                                f"SELECT source_key,catalog_item_id,metadata_json FROM catalog_origins "
                                f"WHERE source_kind='eagle' AND source_key IN ({placeholders})"
                            ),
                            {f"item_{index}": item_id for index, item_id in enumerate(item_ids)},
                        ).mappings()
                    }

                unchanged = []
                for row in page.items:
                    item_id = str(row.get("id") or "")
                    item_type = str(row.get("media_type") or "")
                    if not item_id or item_type not in {"image", "video"}:
                        continue
                    fingerprint = self._eagle_item_fingerprint(row)
                    existing = stored.get(item_id)
                    existing_metadata = _json(existing["metadata_json"], {}) if existing else {}
                    is_unchanged = bool(
                        cursor.get("mode") != "full"
                        and existing
                        and existing_metadata.get("source_fingerprint") == fingerprint
                        and existing_metadata.get("star") == row.get("star")
                        and existing_metadata.get("fingerprint_version")
                        == EAGLE_SYNC_FINGERPRINT_VERSION
                    )
                    if is_unchanged:
                        unchanged.append(
                            {
                                "source_key": item_id,
                                "item_id": existing["catalog_item_id"],
                                "seen": cursor["scan_id"],
                            }
                        )
                        cursor["skipped"] = int(cursor.get("skipped") or 0) + 1
                        continue

                    description = str(row.get("description") or "")
                    description, cast = split_cast_note(description) if item_type == "video" else (description, None)
                    refresh = eagle_refresh_data(description) if item_type == "video" else None
                    if existing and refresh is not None and refresh.get("sourceStatus") == "http_404":
                        import_eagle_refresh(
                            conn, existing["catalog_item_id"], source=EAGLE_REFRESH_PREFIX + item_id,
                            description=description, url=str(row.get("original_url") or ""), data=refresh,
                        )
                        existing_metadata.update(source_fingerprint=fingerprint, star=row.get("star"),
                                                 fingerprint_version=EAGLE_SYNC_FINGERPRINT_VERSION)
                        conn.execute(text("""UPDATE catalog_origins SET metadata_json=:metadata
                            WHERE source_kind='eagle' AND source_key=:source_key"""),
                            {"metadata": json.dumps(existing_metadata, ensure_ascii=False), "source_key": item_id})
                        unchanged.append({"source_key": item_id, "item_id": existing["catalog_item_id"],
                                          "seen": cursor["scan_id"]})
                        cursor["changed"] = int(cursor.get("changed") or 0) + 1
                        continue
                    if existing and refresh is None:
                        conn.execute(
                            text(
                                "DELETE FROM catalog_item_tags "
                                "WHERE catalog_item_id=:item AND source IN ('eagle','source')"
                            ),
                            {"item": existing["catalog_item_id"]},
                        )
                    detail = f"/EAGLE_{item_type}/{quote(item_id)}/"
                    metadata = {
                        "ext": row.get("ext"),
                        "folders": row.get("folders") or [],
                        "source_fingerprint": fingerprint,
                        "fingerprint_version": EAGLE_SYNC_FINGERPRINT_VERSION,
                        "modified_at": row.get("modified_at") or None,
                        "star": row.get("star"),
                    }
                    catalog_id = self._upsert(
                        conn,
                        identity_key=f"eagle:{item_id}",
                        source_kind="eagle",
                        source_key=item_id,
                        item_type=item_type,
                        title=str(row.get("name") or "Untitled"),
                        description=description,
                        thumbnail_ref=str(row.get("thumbnail_route") or ""),
                        detail_uri=detail,
                        original_url=str(row.get("original_url") or ""),
                        tags=[(str(tag), "eagle") for tag in row.get("tags") or []],
                        captured_at=str(row.get("captured_at") or ""),
                        source_updated_at=str(row.get("modified_at") or ""),
                        metadata=metadata,
                        content_fingerprint=fingerprint,
                        prefer=True,
                        seen_at=str(cursor["scan_id"]),
                        eagle_refresh=refresh,
                    )
                    if cast and not existing:
                        restore_cast(conn, catalog_id, cast)
                    cursor["changed"] = int(cursor.get("changed") or 0) + 1

                if unchanged:
                    conn.execute(
                        text(
                            "UPDATE catalog_origins SET last_seen_at=:seen,stale=0 "
                            "WHERE source_kind='eagle' AND source_key=:source_key"
                        ),
                        unchanged,
                    )
                    conn.execute(
                        text(
                            "UPDATE catalog_items SET is_deleted=0,availability='available' "
                            "WHERE id=:item_id AND (is_deleted IS NOT 0 OR availability IS NOT 'available')"
                        ),
                        unchanged,
                    )

                next_offset = offset + len(page.items)
                if next_offset <= offset and next_offset < int(cursor["total"]):
                    raise RuntimeError("Eagle catalog pagination did not advance")
                cursor.update(
                    {
                        "next_offset": next_offset,
                        "last_page_offset": offset,
                        "last_page_digest": self._eagle_page_digest(page.items),
                    }
                )
                batch_time = utc_now_text()
                self._write_eagle_cursor(
                    conn,
                    cursor=cursor,
                    source_signature=source_signature,
                    item_count=previous_count,
                    synced_at=batch_time,
                )

            self._publish_status(
                "eagle",
                "syncing",
                attempt=attempt,
                max_attempts=max_attempts,
                processed=min(int(cursor["next_offset"]), int(cursor["total"])),
                total=int(cursor["total"]),
                changed=int(cursor["changed"]),
                skipped=int(cursor["skipped"]),
                resumed=resumed,
                full_rescan=cursor.get("mode") == "full",
                error=None,
                synced_at=batch_time,
            )

        final_source = get_eagle_catalog_source(force=True)
        library.require_source(final_source)
        final_signature, final_snapshot = self._eagle_source_tokens(final_source)
        if final_signature != source_signature or (
            source_snapshot and final_snapshot and final_snapshot != source_snapshot
        ):
            raise RuntimeError(
                "Eagle library changed during catalog sync; the next run will restart safely"
            )

        completed_at = utc_now_text()
        if get_eagle_catalog_folders(detailed=True) != (folder_library, folders):
            raise RuntimeError("Eagle folders changed during catalog sync; retry with the new snapshot")
        with self.database.write_transaction() as conn:
            locked_source = get_eagle_catalog_source(force=True, include_folder_covers=True)
            library.require_source(locked_source, conn=conn)
            if self._eagle_source_tokens(locked_source) != (source_signature, source_snapshot):
                raise RuntimeError("Eagle library changed before deletion reconciliation")
            if get_eagle_catalog_folders(detailed=True) != (folder_library, folders):
                raise RuntimeError("Eagle folders changed before deletion reconciliation")
            seen_count = int(
                conn.execute(
                    text(
                        "SELECT COUNT(*) FROM catalog_origins "
                        "WHERE source_kind='eagle' AND source_key NOT LIKE 'folder:%' AND last_seen_at=:scan_id"
                    ),
                    {"scan_id": cursor["scan_id"]},
                ).scalar()
                or 0
            )
            if seen_count != int(cursor.get("total") or 0):
                raise RuntimeError(
                    "Eagle returned an unstable item order; the next run will restart safely"
                )
            album_count = sync_albums(self, conn, folders=folders, library=source_signature,
                                      library_path=locked_source.get("path"),
                                      scan_id=cursor["scan_id"], full_rescan=cursor["mode"] == "full")
            deleted = conn.execute(
                text(
                    "UPDATE catalog_origins SET stale=1 "
                    "WHERE source_kind='eagle' AND stale=0 AND last_seen_at<>:scan_id"
                ),
                {"scan_id": cursor["scan_id"]},
            ).rowcount
            conn.execute(
                text(
                    """
                    UPDATE catalog_items SET is_deleted=1,availability='missing'
                    WHERE id IN (
                        SELECT catalog_item_id FROM catalog_origins
                        WHERE source_kind='eagle' AND stale=1
                    )
                    AND NOT EXISTS (
                        SELECT 1 FROM catalog_origins live
                        WHERE live.catalog_item_id=catalog_items.id AND live.stale=0
                    )
                    """
                )
            )
            count = int(
                conn.execute(
                    text(
                        "SELECT COUNT(*) FROM catalog_origins "
                        "WHERE source_kind='eagle' AND stale=0"
                    )
                ).scalar()
                or 0
            )
            conn.execute(
                text(
                    """
                    INSERT INTO catalog_sync_state(
                        source_kind,source_signature,status,item_count,error_message,
                        synced_at,cursor_version,cursor_json
                    ) VALUES('eagle',:signature,'complete',:count,NULL,:synced_at,:version,NULL)
                    ON CONFLICT(source_kind) DO UPDATE SET
                        source_signature=excluded.source_signature,status='complete',
                        item_count=excluded.item_count,error_message=NULL,
                        synced_at=excluded.synced_at,cursor_version=excluded.cursor_version,
                        cursor_json=NULL
                    """
                ),
                {
                    "signature": source_signature,
                    "count": count,
                    "synced_at": completed_at,
                    "version": EAGLE_SYNC_CURSOR_VERSION,
                },
            )
            conn.execute(text("""
                INSERT INTO runtime_state(component,heartbeat_at,metadata_json)
                VALUES('eagle_completed_snapshot',:now,:metadata)
                ON CONFLICT(component) DO UPDATE SET
                    heartbeat_at=excluded.heartbeat_at,metadata_json=excluded.metadata_json
            """), {"now": completed_at, "metadata": json.dumps({
                "key": snapshot_key(locked_source, cursor["total"]),
                "cover_signature": cover_signature(locked_source)})})
            from .album_credit_review import refresh_after_eagle_sync
            refresh_after_eagle_sync(conn, source_signature, folders)
            favorites_added = _import_five_star_favorites(conn, completed_at)
        return {
            "count": count,
            "favorites_added": favorites_added,
            "album_count": album_count,
            "processed": int(cursor.get("total") or 0),
            "total": int(cursor.get("total") or 0),
            "changed": int(cursor.get("changed") or 0),
            "skipped": int(cursor.get("skipped") or 0),
            "deleted": max(0, int(deleted or 0)),
            "resumed": resumed,
            "full_rescan": cursor.get("mode") == "full",
            "synced_at": completed_at,
        }
