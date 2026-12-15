"""Opt-in, low-impact change detection for Catalog source projections.

The watcher runs only in the dedicated worker process.  It deliberately uses
small source fingerprints and the existing durable job queue instead of trying
to synchronize inside a web request or introducing a second queue.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sys
import time
from collections.abc import Callable, Mapping
from datetime import datetime, timezone
from pathlib import Path
from threading import Event
from typing import Any

from sqlalchemy import text

from src.flowinone.config import CHROME_BOOKMARK_PATH, DB_route_external
from src.file_handler.eagle_integration import get_eagle_catalog_source
from src.file_handler.local_changes import merge_paths
from src.flowinone.paths import item_database_path
from src.flowinone.resource_library.canonical import hash_text
from src.flowinone.resource_library.database import ResourceDatabase
from src.flowinone.resource_library.jobs import JobQueue
from src.flowinone.identifiers import new_id, utc_now_text

from .eagle_library import COVER_SIGNATURE_PREFIX, cover_signature
from .local_events import MacLocalEvents


CATALOG_SOURCE_WATCH_COMPONENT = "catalog_source_watcher"
CATALOG_SOURCE_WATCH_SOURCES = ("local", "eagle", "bookmarks", "resources")
DEFAULT_POLL_INTERVAL_SECONDS = 30
DEFAULT_DEBOUNCE_SECONDS = 8
DEFAULT_LOCAL_MAX_DIRECTORIES = 20_000
OBSERVATION_CHECKPOINT_SECONDS = 120


def _bounded_integer(value: Any, default: int, minimum: int, maximum: int) -> int:
    try:
        return max(minimum, min(int(value), maximum))
    except (TypeError, ValueError):
        return default


def _enabled_from_environment() -> bool:
    return os.environ.get("FLOWINONE_SOURCE_WATCHER", "0").lower() in {
        "1",
        "true",
        "yes",
    }


def _file_signature(path: Path) -> str | None:
    try:
        stat = path.expanduser().resolve().stat()
    except OSError:
        return None
    return f"{path.expanduser().resolve()}:{stat.st_mtime_ns}:{stat.st_size}"


def _local_root_signature(root: str | Path | None) -> str | None:
    """Fingerprint directory structure without reading media file contents.

    A direct file addition/removal updates its parent directory mtime, so
    tracking directory names and mtimes catches catalog-relevant local changes
    while avoiding a costly hash of every media file.  The cap keeps an
    accidentally broad root from monopolising the worker.
    """
    if not root:
        return None
    resolved = Path(root).expanduser().resolve()
    if not resolved.is_dir():
        return None
    limit = _bounded_integer(
        os.environ.get("FLOWINONE_WATCH_LOCAL_MAX_DIRECTORIES"),
        DEFAULT_LOCAL_MAX_DIRECTORIES,
        100,
        100_000,
    )
    digest = hashlib.sha256()
    seen = 0
    try:
        for current, directories, _files in os.walk(resolved, followlinks=False):
            directories[:] = sorted(
                entry for entry in directories if not entry.startswith(".")
            )
            current_path = Path(current)
            stat = current_path.stat()
            digest.update(
                f"{current_path.relative_to(resolved)}:{stat.st_mtime_ns}:".encode()
            )
            seen += 1
            if seen > limit:
                return None
    except OSError:
        return None
    return f"{resolved}:{seen}:{digest.hexdigest()}"


def _eagle_signature() -> str | None:
    try:
        source = get_eagle_catalog_source(force=True, include_folder_covers=True)
    except Exception:
        return None
    identity = str(source.get("identity") or "")
    version = str(source.get("version") or "")
    if not identity:
        return None
    return cover_signature(source) or (f"{identity}:{version}" if version else None)


def _resource_signature(database: ResourceDatabase) -> str:
    with database.engine.connect() as conn:
        generation, revision = conn.exec_driver_sql(
            "SELECT generation, revision FROM resource_change_state WHERE id=1"
        ).one()
    return f"resources-revision:{generation}:{revision}"


class CatalogSourceWatcher:
    """Persist source observations and queue debounced incremental syncs."""

    def __init__(
        self,
        database: ResourceDatabase,
        *,
        queue: JobQueue | None = None,
        signatures: Mapping[str, Callable[[], str | None]] | None = None,
        poll_interval_seconds: int | None = None,
        debounce_seconds: int | None = None,
        stop_event: Event | None = None,
        local_events: MacLocalEvents | None = None,
    ) -> None:
        self.database = database
        self.queue = queue or JobQueue(database)
        self.poll_interval_seconds = _bounded_integer(
            poll_interval_seconds
            if poll_interval_seconds is not None
            else os.environ.get("FLOWINONE_SOURCE_WATCH_INTERVAL_SECONDS"),
            DEFAULT_POLL_INTERVAL_SECONDS,
            5,
            3600,
        )
        self.debounce_seconds = _bounded_integer(
            debounce_seconds
            if debounce_seconds is not None
            else os.environ.get("FLOWINONE_SOURCE_WATCH_DEBOUNCE_SECONDS"),
            DEFAULT_DEBOUNCE_SECONDS,
            0,
            300,
        )
        self.stop_event = stop_event or Event()
        self._local_events = local_events
        self._local_due = float("inf")
        self._chrome_bookmarks = Path(CHROME_BOOKMARK_PATH) if signatures is None else None
        if signatures is None:
            if sys.platform == "darwin" and self._local_events is None:
                self._local_events = MacLocalEvents(DB_route_external, self.database.path)
            signatures = {
                "eagle": _eagle_signature,
                "bookmarks": lambda: _file_signature(self._chrome_bookmarks),
                "resources": lambda: _resource_signature(self.database),
            }
            if self._local_events is None:
                signatures = {
                    "local": lambda: _local_root_signature(DB_route_external)
                    or _file_signature(item_database_path()),
                    **signatures,
                }
        self.signatures = dict(signatures)

    @staticmethod
    def _parse_metadata(value: Any) -> dict[str, Any]:
        try:
            parsed = json.loads(str(value or "{}"))
        except (TypeError, ValueError, json.JSONDecodeError):
            parsed = {}
        return parsed if isinstance(parsed, dict) else {}

    def _state(self) -> dict[str, Any]:
        from src.flowinone.bookmarks.mirror import mirror_enabled

        with self.database.engine.connect() as conn:
            raw = conn.execute(
                text(
                    "SELECT metadata_json FROM runtime_state "
                    "WHERE component=:component"
                ),
                {"component": CATALOG_SOURCE_WATCH_COMPONENT},
            ).scalar_one_or_none()
            state = self._parse_metadata(raw)
            mirror = "enabled" not in state and mirror_enabled(conn)
        state['_auto_mirror'] = mirror
        state["enabled"] = bool(
            state.get("enabled", _enabled_from_environment() or mirror)
        )
        state["sources"] = (
            state.get("sources") if isinstance(state.get("sources"), dict) else {}
        )
        return state

    def _store_state(self, state: dict[str, Any], *, now: str | None = None, editing_settings: bool = False) -> bool:
        timestamp = now or utc_now_text()
        with self.database.write_transaction() as conn:
            result = conn.execute(
                text(
                    """
                    INSERT INTO runtime_state(component,heartbeat_at,metadata_json)
                    VALUES(:component,:now,:metadata)
                    ON CONFLICT(component) DO UPDATE SET
                        heartbeat_at=excluded.heartbeat_at,
                        metadata_json=excluded.metadata_json
                    WHERE :editing_settings OR (
                        (CASE WHEN json_valid(runtime_state.metadata_json)
                         THEN json_extract(runtime_state.metadata_json,'$.updated_at') END) IS :updated_at
                        AND (CASE WHEN json_valid(runtime_state.metadata_json)
                             THEN json_extract(runtime_state.metadata_json,'$.revision') END) IS :revision)
                    """
                ),
                {
                    "component": CATALOG_SOURCE_WATCH_COMPONENT,
                    "now": timestamp,
                    "editing_settings": editing_settings,
                    "updated_at": state.get("updated_at"),
                    "revision": state.get("revision"),
                    "metadata": json.dumps({k:v for k,v in state.items() if k!='_auto_mirror' and not(k=='enabled' and state.get('_auto_mirror'))}, ensure_ascii=False, sort_keys=True),
                },
            )
            return bool(result.rowcount)

    @staticmethod
    def _seconds_since(timestamp: str | None, now: datetime) -> float:
        if not timestamp:
            return float("inf")
        try:
            recorded = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        except ValueError:
            return float("inf")
        if recorded.tzinfo is None:
            recorded = recorded.replace(tzinfo=timezone.utc)
        return max(0.0, (now - recorded).total_seconds())

    def set_enabled(self, enabled: bool) -> dict[str, Any]:
        state = self._state()
        state['_auto_mirror'] = False
        state["enabled"] = bool(enabled)
        state["updated_at"] = datetime.now(timezone.utc).isoformat()
        # Two Windows settings writes can share the same clock tick.
        state["revision"] = new_id()
        self._store_state(state, now=state["updated_at"], editing_settings=True)
        return self.status()

    def _indexed_eagle_covers(self) -> str | None:
        """None for a new catalog, empty for an older index needing reconciliation."""
        with self.database.engine.connect() as conn:
            return conn.exec_driver_sql("""
                SELECT COALESCE(json_extract(r.metadata_json,'$.cover_signature'), '')
                FROM catalog_sync_state s
                LEFT JOIN runtime_state r ON r.component='eagle_completed_snapshot'
                WHERE s.source_kind='eagle' AND s.source_signature<>''
            """).scalar()

    def _queue_source(self, source: str, signature: str, local_delta: dict | None = None) -> dict[str, Any]:
        payload = {
            "sources": [source],
            "full_rescan": False,
            "trigger": "source_watcher",
            "source_signature": signature,
        }
        if source == "local":
            # Raw local media changes must be indexed before Catalog can see
            # them; the crawler remains in the worker process.
            payload["refresh_local_index"] = True
            if local_delta:
                payload["local_delta"] = local_delta
            elif self._local_events is not None:
                payload["full_rescan"] = True
        return self.queue.queue(
            "catalog_sync",
            resource_id=None,
            payload=payload,
            input_hash=hash_text(json.dumps(payload, ensure_ascii=False, sort_keys=True))[
                :16
            ],
            priority=15,
            # Eagle can return to an already synchronized set of folder covers.
            force=source == "eagle" and signature.startswith(COVER_SIGNATURE_PREFIX),
        )

    def process_once(self, *, local_only: bool = False) -> dict[str, Any]:
        return self.status(self._observe(local_only=local_only))

    def _observe_chrome_nodes(self, previous, file_signature):
        """Keep file observation, bookmark content and job identity separate."""
        last_file = previous.get("file_signature")
        if last_file == file_signature or (
            last_file is None and previous.get("signature") == file_signature
            and previous.get("state") != "changed"
        ):
            if last_file and previous.get("state") == "unavailable":
                if previous.get("error"):
                    previous["state"] = "error"
                elif previous.get("job_id"):
                    previous["state"] = "queued"
                elif previous.get("changed_at"):
                    previous["state"] = "changed"
            return previous["signature"], previous, {}

        from src.flowinone.bookmarks.backfill import read_bookmarks
        from src.flowinone.bookmarks.mirror import mirror_source, validate_mirror_identities
        from src.flowinone.bookmarks.node_fingerprint import record_snapshot_fields, snapshot_fingerprint

        path = self._chrome_bookmarks
        with self.database.engine.connect() as conn:
            conn.exec_driver_sql("BEGIN")
            source = mirror_source(conn, str(path))
            if source is None or not source["last_synced_at"]:
                return file_signature, previous, {}
            # Let an in-flight sync publish its projection before testing
            # whether the latest file is a no-op against that projection.
            running = conn.exec_driver_sql("""
                SELECT 1 FROM processing_jobs
                WHERE job_type='catalog_sync' AND status='running'
                AND EXISTS (SELECT 1 FROM json_each(payload_json, '$.sources') WHERE value='bookmarks')
                LIMIT 1
            """).scalar()
            if running:
                return None
            try:
                records, raw_hash = read_bookmarks(path)
                validate_mirror_identities(records)
            except ValueError as exc:
                if _file_signature(path) != file_signature:
                    return None
                signature = previous.get("signature") or file_signature
                return signature, {**previous, "signature": signature, "state": "error",
                                   "error": str(exc)[:300]}, {"file_signature": file_signature}
            if _file_signature(path) != file_signature:
                return None
            nodes = {record["guid"]: snapshot_fingerprint(record_snapshot_fields(record)) for record in records}
            matches_index = raw_hash == source["last_snapshot_sha256"] or nodes == dict(conn.execute(text("""
                SELECT guid, snapshot_fingerprint FROM chrome_bookmark_nodes WHERE source_id=:source
            """), {"source": source["id"]}).all())

        digest = hashlib.sha256()
        for guid, fingerprint in sorted(nodes.items()):
            digest.update(guid.encode("utf-8"))
            digest.update(fingerprint)
        node_signature = digest.hexdigest()
        tokens = {"file_signature": file_signature, "node_signature": node_signature}
        if matches_index:
            if not previous.get("signature") or previous.get("state") in {"changed", "error", "unavailable"}:
                previous = {"signature": file_signature, "state": "watching"}
            return previous["signature"], previous, tokens

        if previous.get("state") in {"error", "unavailable"}:
            previous.pop("error", None)
            if previous.get("job_id"):
                previous["state"] = "queued"
            else:
                previous["state"] = "changed" if previous.get("changed_at") else "watching"
        if previous.get("node_signature") == node_signature:
            job = self.queue.get(previous["job_id"]) if previous.get("job_id") else None
            if previous.get("state") != "queued" or (job and job["status"] in {"pending", "running", "retry"}):
                return previous["signature"], previous, tokens
        if not previous.get("signature"):
            previous = {"signature": "indexed-chrome-mirror", "state": "watching"}
        # A genuine edit can restore an older snapshot whose job already ran.
        signature = hash_text(f"{previous['signature']}:{file_signature}:{node_signature}")
        return signature, previous, tokens

    def _observe(self, *, local_only: bool) -> dict[str, Any]:
        """Observe settled Local events independently of the periodic fingerprints."""
        state = self._state()
        local_events = self._local_events
        self._local_due = float("inf")
        if local_events and (not state["enabled"] or state.get("_auto_mirror")):
            local_events.close()
        if not state["enabled"]:
            return state
        now = datetime.now(timezone.utc)
        now_text = now.replace(microsecond=0).isoformat()
        sources = state["sources"].copy()
        observed_local = False
        observed_sources = []
        scheduled = () if local_only else tuple(self.signatures)
        if local_events:
            scheduled = ("local", *scheduled)
        for source in scheduled:
            if state.get('_auto_mirror') and source!='bookmarks':
                continue
            observed_sources.append(source)
            previous = dict(sources.get(source) or {})
            bookmark_tokens = {}
            is_event_source = source == "local" and local_events is not None
            if source == 'eagle':
                from .eagle_library import EagleLibraryService
                library = EagleLibraryService(self.database)
                if library.primary() and not library.status()['allowed']:
                    sources[source] = {**previous, 'state': 'unavailable',
                        'error': '目前不是主要庫或 Eagle 無法連線；已暫停 Eagle 同步。'}
                    continue
            try:
                if is_event_source:
                    prior_signature = str(previous.get("signature") or "")
                    if not prior_signature.startswith(local_events.prefix):
                        # A directory fingerprint is not an event cursor.
                        previous = {}
                        prior_signature = ""
                    signature = local_events.signature(prior_signature, check_root=not local_only)
                else:
                    signature = self.signatures[source]()
                    if source == "bookmarks" and self._chrome_bookmarks is not None and signature is not None:
                        observation = self._observe_chrome_nodes(previous, signature)
                        if observation is None:
                            observed_sources.pop()
                            continue
                        signature, previous, bookmark_tokens = observation
            except Exception as exc:  # pragma: no cover - provider boundary
                if is_event_source:
                    local_events.close()
                sources[source] = {
                    **previous,
                    "state": "error",
                    "error": str(exc)[:300],
                }
                continue
            if signature is None:
                sources[source] = {
                    **previous,
                    "state": "unavailable",
                }
                continue
            observed_local |= is_event_source
            if previous.get("state") in ({"unavailable", "error"} if is_event_source else {"unavailable"}):
                pending = (
                    (is_event_source or source == "eagle")
                    and previous.get("changed_at") and not previous.get("queued_at")
                )
                previous["state"] = "changed" if pending else "watching"
                previous.pop('error', None)
            # Covers can change before the first poll. Startup may also finish
            # indexing that change while the watcher waits for it to settle.
            establish_baseline = not previous.get("signature")
            if (source == "eagle" and signature.startswith(COVER_SIGNATURE_PREFIX)
                    and (establish_baseline or previous.get("state") == "changed")):
                indexed = self._indexed_eagle_covers()
                if indexed is not None:
                    establish_baseline = indexed == signature
            if establish_baseline:
                sources[source] = {
                    "signature": signature,
                    "state": "watching",
                    **bookmark_tokens,
                }
                if source=='bookmarks' and state.get('_auto_mirror'):
                    job = self._queue_source(source,signature)
                    sources[source].update(state='queued',job_id=job['id'],queued_at=now_text)
                continue
            if previous.get("signature") != signature or (is_event_source and local_events.paths):
                local_delta = None
                if is_event_source and not local_events.reconcile_all:
                    pending = previous.get("state") == "changed"
                    prior = previous.get("local_delta") if pending else {"paths": {}}
                    if prior is not None:
                        paths = merge_paths(prior["paths"], local_events.paths)
                        if paths:
                            local_delta = {"root": str(local_events.root), "paths": paths}
                previous = {
                    "signature": signature,
                    "state": "changed",
                    "changed_at": now.isoformat() if is_event_source else now_text,
                }
                if local_delta:
                    previous["local_delta"] = local_delta
            if previous.get("state") == "changed":
                remaining = self.debounce_seconds - self._seconds_since(previous.get("changed_at"), now)
                if remaining <= 0:
                    if source == "eagle" and library.primary():
                        # Startup and the opt-in watcher can see the same change.
                        job = library.queue_sync(watcher_signature=signature)
                    else:
                        job = self._queue_source(source, signature, previous.pop("local_delta", None))
                    previous.update(
                        state="queued", job_id=job["id"], queued_at=now_text, job_status=job.get("status"),
                    )
                elif is_event_source:
                    self._local_due = time.monotonic() + remaining
            sources[source] = {**previous, **bookmark_tokens}
        checkpoint_due = not local_only and (
            self._seconds_since(state.get("last_checked_at"), now) >= OBSERVATION_CHECKPOINT_SECONDS
        )
        if sources == state["sources"] and not checkpoint_due:
            return state
        # Persist cursor and status changes immediately. Identical polls only
        # advance the cross-process observation timestamps at checkpoints.
        for source in observed_sources:
            sources[source]["observed_at"] = now_text
        if not local_only:
            state["last_checked_at"] = now_text
        state["sources"] = sources
        if self._store_state(state, now=now_text) and observed_local:
            local_events.acknowledge()
        return state

    def status(self, state: dict[str, Any] | None = None) -> dict[str, Any]:
        state = state or self._state()
        rendered_sources: dict[str, dict[str, Any]] = {}
        for source in CATALOG_SOURCE_WATCH_SOURCES:
            source_state = dict((state.get("sources") or {}).get(source) or {})
            source_state.pop("local_delta", None)
            source_state.pop("file_signature", None)
            source_state.pop("node_signature", None)
            job_id = source_state.get("job_id")
            if job_id and source_state.get("state") not in {"unavailable", "error"}:
                job = self.queue.get(str(job_id))
                if job:
                    source_state["job_status"] = job.get("status")
                    if job.get("status") == "complete":
                        source_state["state"] = "complete"
                    elif job.get("status") in {"failed", "retry", "running"}:
                        source_state["state"] = str(job.get("status"))
                        source_state["error"] = job.get("error_message")
            rendered_sources[source] = source_state
        return {
            "enabled": bool(state.get("enabled")),
            "chrome_only": bool(state.get("_auto_mirror")),
            "poll_interval_seconds": self.poll_interval_seconds,
            "debounce_seconds": self.debounce_seconds,
            "last_checked_at": state.get("last_checked_at"),
            "local_detection": "events" if self._local_events else "polling",
            "sources": rendered_sources,
        }

    def run_forever(self) -> None:
        from .eagle_library import EagleLibraryService
        startup_pending = True
        local_events = self._local_events
        next_poll = time.monotonic()
        try:
            while not self.stop_event.is_set():
                now = time.monotonic()
                poll = now >= next_poll
                local_due = local_events and (local_events.changed or now >= self._local_due)
                if poll or local_due:
                    if poll and startup_pending:
                        try:
                            startup_pending = not EagleLibraryService(self.database).check_startup()
                        except Exception:
                            logging.getLogger(__name__).exception("Eagle startup check will retry")
                    try:
                        self._observe(local_only=not poll)
                    except Exception:  # pragma: no cover - transient database/queue failures
                        # Leave the event cursor uncommitted so the next poll can retry.
                        if local_events:
                            local_events.changed = False
                        self._local_due = float("inf")
                    if poll:
                        next_poll = time.monotonic() + self.poll_interval_seconds
                delay = min(next_poll, self._local_due) - time.monotonic()
                if delay > 0 and not self.stop_event.is_set():
                    if local_events and local_events.stream:
                        # A bounded wait also lets the stop signal interrupt an idle stream.
                        local_events.stream.wait(min(delay, 1))
                    else:
                        self.stop_event.wait(delay)
        finally:
            if local_events:
                local_events.close()

    def stop(self) -> None:
        self.stop_event.set()


__all__ = [
    "CATALOG_SOURCE_WATCH_COMPONENT",
    "CATALOG_SOURCE_WATCH_SOURCES",
    "CatalogSourceWatcher",
]
