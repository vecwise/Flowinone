"""Background runtime for durable resource enrichment jobs."""

from __future__ import annotations

import json
import logging
import os
import threading
import time
import uuid
from concurrent.futures import Future, ThreadPoolExecutor
from functools import cached_property
from typing import Optional, TYPE_CHECKING

from sqlalchemy import text
from src.flowinone.catalog.locking import database_is_locked

from .database import ResourceDatabase, get_resource_database
from .jobs import RETIRED_EAGLE_CAST_JOB, JobQueue
from src.flowinone.identifiers import utc_now_text

if TYPE_CHECKING:
    from .enrichment import EnrichmentService

LOGGER = logging.getLogger(__name__)


class ResourceWorker:
    """Small local worker; the SQLite lease makes crashes and restarts recoverable."""

    def __init__(self, database: Optional[ResourceDatabase] = None, max_workers: int = 2):
        self.database = database or get_resource_database()
        self.queue = JobQueue(self.database)
        self.max_workers = max(1, min(max_workers, 4))
        self.owner = f"{os.getpid()}:{uuid.uuid4().hex}"
        self.stop_event = threading.Event()
        self._last_heartbeat = 0.0

    @cached_property
    def enrichment(self) -> EnrichmentService:
        from .enrichment import EnrichmentService

        return EnrichmentService(self.database)

    def _claim(self, slots: int) -> list[dict]:
        # Different attempts for the same job may overlap even inside this process.
        return self.queue.claim(f"{self.owner}:{uuid.uuid4().hex}", limit=slots)

    def _heartbeat(self, active_jobs=()) -> None:
        now = time.monotonic()
        if now - self._last_heartbeat < 20:
            return
        with self.database.write_transaction() as conn:
            conn.execute(
                text(
                    "INSERT INTO runtime_state(component,heartbeat_at,metadata_json) "
                    "VALUES('worker',:now,:metadata) "
                    "ON CONFLICT(component) DO UPDATE SET "
                    "heartbeat_at=:now,metadata_json=:metadata"
                ),
                {
                    "now": utc_now_text(),
                    "metadata": json.dumps(
                        {"owner": self.owner, "max_workers": self.max_workers}
                    ),
                },
            )
            self.queue.renew(conn, active_jobs)
        self._last_heartbeat = now

    def _process(self, job: dict) -> None:
        started = time.monotonic()
        owner = job.get("lease_owner")
        try:
            if job.get("job_type") == "catalog_sync":
                from src.flowinone.catalog.service import CatalogSyncService

                payload = job.get("payload") or {}
                sources = tuple(payload.get("sources") or ())
                result = CatalogSyncService(self.database).refresh_sources(
                    sources,
                    refresh_local_index=bool(payload.get("refresh_local_index")),
                    full_rescan=bool(payload.get("full_rescan")),
                    local_delta=payload.get("local_delta"),
                )
                failures = [
                    f"{source}: {state.get('error') or 'sync failed'}"
                    for source, state in result.items()
                    if state.get("status") == "failed"
                ]
                if failures:
                    raise RuntimeError("; ".join(failures))
            elif job.get("job_type") == "catalog_web_metrics":
                from src.flowinone.catalog.web_metrics import WebMetricsService
                WebMetricsService(self.database).refresh(job['payload']['metric_key'])
            elif job.get("job_type") == RETIRED_EAGLE_CAST_JOB:
                self._retry_bookkeeping(self.queue.cancel_retired_eagle_cast)
                return
            elif job.get('job_type') == 'catalog_image_thumbnail':
                from src.flowinone.catalog.media_thumbnails import generate_image_cover

                generate_image_cover(job['payload'])
            elif job.get('job_type') == 'catalog_face_index':
                from src.flowinone.catalog.face_jobs import run
                run(self.database, **job['payload'])
            elif job.get('job_type') == 'catalog_explore':
                from src.flowinone.catalog.explore import analyze
                analyze(self.database, **job['payload'])
            elif job.get("job_type") == "catalog_similarity":
                from src.flowinone.catalog.similarity import CatalogSimilarityService

                payload = job.get("payload") or {}
                CatalogSimilarityService(self.database).analyze_local_images(
                    limit=int(payload.get("limit") or 20_000),
                    force=bool(payload.get("force")),
                )
            else:
                self.enrichment.process_job(job)
        except Exception as exc:
            status = self._retry_bookkeeping(
                lambda: self.queue.fail(str(job["id"]), str(exc), owner=owner)
            )
            if status == "lost":
                LOGGER.warning("Ignoring stale failure for job %s", job["id"])
                return
            if job.get("resource_id"):
                self._retry_bookkeeping(lambda: self.enrichment.record_failure(job["resource_id"], str(exc)))
            LOGGER.warning(
                "resource_job_failed",
                extra={
                    "event": "resource_job_failed",
                    "resource_id": job.get("resource_id"),
                    "job_id": job.get("id"),
                    "job_type": job.get("job_type"),
                    "duration_ms": int((time.monotonic() - started) * 1000),
                    "status": status,
                    "error_type": type(exc).__name__,
                },
            )
            return
        finally:
            # A running fetch may finish after Chrome removed its last source.
            # Its DB write is fenced by foreign keys; reclaim any late files.
            resource_id = job.get('resource_id')
            if resource_id:
                with self.database.engine.connect() as conn:
                    exists = conn.execute(text('SELECT 1 FROM resources WHERE id=:id'),{'id':resource_id}).scalar()
                if not exists:
                    from src.flowinone.bookmarks.mirror import prune_resource_files
                    prune_resource_files(self.database, resource_ids=(resource_id,))
        if not self._retry_bookkeeping(lambda: self.queue.complete(str(job["id"]), owner=owner)):
            LOGGER.warning("Ignoring stale completion for job %s", job["id"])
            return
        LOGGER.info(
            "resource_job_complete",
            extra={
                "event": "resource_job_complete",
                "resource_id": job.get("resource_id"),
                "job_id": job.get("id"),
                "job_type": job.get("job_type"),
                "duration_ms": int((time.monotonic() - started) * 1000),
                "status": "complete",
            },
        )

    def _retry_bookkeeping(self, operation):
        """Retry an acknowledgement, never repeat the completed job's work."""
        while True:
            try:
                return operation()
            except Exception as exc:
                if not database_is_locked(exc) or self.stop_event.is_set():
                    raise
                LOGGER.warning("worker job acknowledgement deferred while SQLite is busy")
                if self.stop_event.wait(0.75):
                    raise

    def _run_loop(self, *, stop_when_idle: bool, max_jobs: Optional[int] = None) -> int:
        try:
            self._retry_bookkeeping(self.queue.cancel_retired_eagle_cast)
        except Exception as exc:
            if self.stop_event.is_set() and database_is_locked(exc):
                return 0
            raise
        completed = 0
        futures: dict[Future, dict] = {}
        with ThreadPoolExecutor(
            max_workers=self.max_workers,
            thread_name_prefix="flowinone-resource",
        ) as executor:
            while not self.stop_event.is_set():
                try:
                    self._heartbeat(futures.values())
                except Exception:
                    LOGGER.warning("worker heartbeat failed", exc_info=True)
                for future, job in list(futures.items()):
                    if not future.done():
                        continue
                    try:
                        future.result()
                    except Exception:
                        LOGGER.exception("Failed to finish job %s", job["id"])
                    futures.pop(future, None)
                    completed += 1

                if max_jobs is not None and completed >= max_jobs and not futures:
                    break
                slots = self.max_workers - len(futures)
                if max_jobs is not None:
                    slots = min(slots, max_jobs - completed - len(futures))
                try:
                    claimed = self._claim(slots) if slots > 0 else []
                except Exception as exc:
                    if not database_is_locked(exc):
                        raise
                    LOGGER.warning("worker job claim deferred while SQLite is busy")
                    self.stop_event.wait(0.75)
                    continue
                for job in claimed:
                    futures[executor.submit(self._process, job)] = job

                if stop_when_idle and not claimed and not futures:
                    break
                if not claimed:
                    self.stop_event.wait(0.75)
        return completed

    def run_until_idle(self, max_jobs: Optional[int] = None) -> int:
        """Process ready work and return once the queue has no immediately ready jobs."""
        return self._run_loop(stop_when_idle=True, max_jobs=max_jobs)

    def run_forever(self) -> None:
        self._run_loop(stop_when_idle=False)

    def stop(self) -> None:
        self.stop_event.set()


__all__ = ["ResourceWorker"]
