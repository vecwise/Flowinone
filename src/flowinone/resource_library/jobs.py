"""Durable, leased background job queue shared by resource enrichers."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Iterable, Optional

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from .canonical import hash_text
from .database import ResourceDatabase
from src.flowinone.identifiers import new_id, utc_now_text
from .models import ProcessingJob


DEFAULT_LEASE_SECONDS = 180
DEFAULT_JOB_PRIORITIES = {
    "fetch_metadata": 10,
    "download_thumbnail": 20,
    "extract_content": 30,
    "generate_summary": 50,
    "generate_tags": 55,
    "generate_embedding": 80,
    "catalog_similarity": 25,
    "catalog_web_metrics": 70,
}

RETIRED_EAGLE_CAST_JOB = "catalog_eagle_cast"

_CLAIMABLE = """(
    (status IN ('pending','retry') AND run_after <= ?)
    OR (status='running' AND lease_expires_at <= ?)
)"""


class JobQueue:
    """SQLite queue with idempotent keys, retry backoff, and expiring leases."""

    def __init__(self, database: ResourceDatabase):
        self.database = database

    def cancel_retired_eagle_cast(self) -> None:
        now = utc_now_text()
        with self.database.write_transaction() as conn:
            timeout = conn.exec_driver_sql("PRAGMA busy_timeout").scalar_one()
            # Let the worker observe shutdown between cleanup attempts.
            conn.exec_driver_sql(f"PRAGMA busy_timeout={min(timeout, 250)}")
            try:
                conn.execute(
                    update(ProcessingJob)
                    .where(
                        ProcessingJob.job_type == RETIRED_EAGLE_CAST_JOB,
                        ProcessingJob.status.in_(("pending", "retry", "running", "failed")),
                    )
                    .values(
                        status="cancelled", lease_owner=None, lease_expires_at=None,
                        finished_at=now, updated_at=now,
                        error_message=func.coalesce(ProcessingJob.error_message, "Eagle cast write-back is disabled"),
                    )
                )
            finally:
                conn.exec_driver_sql(f"PRAGMA busy_timeout={timeout}")

    def queue_in_session(
        self,
        session: Session,
        job_type: str,
        *,
        resource_id: Optional[str],
        payload: Optional[dict] = None,
        input_hash: Optional[str] = None,
        priority: Optional[int] = None,
        force: bool = False,
    ) -> ProcessingJob:
        payload_json = json.dumps(payload or {}, ensure_ascii=False, sort_keys=True)
        version = input_hash or hash_text(payload_json)[:16]
        target = resource_id or "global"
        job_key = f"{target}:{job_type}:{version}"
        job = session.scalar(select(ProcessingJob).where(ProcessingJob.job_key == job_key))
        now = utc_now_text()
        if job is None:
            job = ProcessingJob(
                id=new_id(),
                job_key=job_key,
                resource_id=resource_id,
                job_type=job_type,
                status="pending",
                priority=priority if priority is not None else DEFAULT_JOB_PRIORITIES.get(job_type, 100),
                payload_json=payload_json,
                input_hash=input_hash,
                run_after=now,
            )
            session.add(job)
        elif (
            force and job.status not in {"pending", "retry", "running"}
        ) or job.status in {"failed", "cancelled"}:
            job.status = "pending"
            job.attempts = 0
            job.run_after = now
            job.lease_owner = None
            job.lease_expires_at = None
            job.error_message = None
            job.finished_at = None
            job.updated_at = now
        return job

    def queue(
        self,
        job_type: str,
        *,
        resource_id: Optional[str],
        payload: Optional[dict] = None,
        input_hash: Optional[str] = None,
        priority: Optional[int] = None,
        force: bool = False,
    ) -> dict:
        with self.database.session(write=True) as session:
            job = self.queue_in_session(
                session,
                job_type,
                resource_id=resource_id,
                payload=payload,
                input_hash=input_hash,
                priority=priority,
                force=force,
            )
            session.flush()
            return self.serialize(job)

    @staticmethod
    def serialize(job: ProcessingJob | dict) -> dict:
        if isinstance(job, dict):
            payload = dict(job)
        else:
            payload = {
                column.name: getattr(job, column.name)
                for column in ProcessingJob.__table__.columns
            }
        raw_payload = payload.get("payload_json")
        try:
            payload["payload"] = json.loads(raw_payload or "{}")
        except (TypeError, ValueError):
            payload["payload"] = {}
        return payload

    def claim(self, owner: str, limit: int = 1, lease_seconds: int = DEFAULT_LEASE_SECONDS) -> list[dict]:
        """Atomically claim ready jobs, including expired leases."""
        if limit <= 0:
            return []
        now_text = utc_now_text()
        with self.database.engine.connect() as conn:
            if conn.exec_driver_sql(
                f"SELECT 1 FROM processing_jobs WHERE {_CLAIMABLE} LIMIT 1",
                (now_text, now_text),
            ).scalar() is None:
                return []
        with self.database.raw_write_connection() as raw:
            try:
                cursor = raw.cursor()
                cursor.execute("BEGIN IMMEDIATE")
                # A wait for another writer must not consume the new lease.
                now = datetime.now(timezone.utc).replace(microsecond=0)
                now_text = now.isoformat()
                lease_until = (now + timedelta(seconds=max(30, lease_seconds))).isoformat()
                rows = cursor.execute(
                    f"""
                    SELECT * FROM processing_jobs
                    WHERE {_CLAIMABLE}
                    ORDER BY priority ASC, run_after ASC, created_at ASC
                    LIMIT ?
                    """,
                    (now_text, now_text, min(limit, 50)),
                ).fetchall()
                columns = [description[0] for description in cursor.description] if cursor.description else []
                claimed: list[dict] = []
                for row in rows:
                    data = dict(zip(columns, row))
                    updated = cursor.execute(
                        f"""
                        UPDATE processing_jobs
                        SET status='running', lease_owner=?, lease_expires_at=?,
                            started_at=COALESCE(started_at, ?), updated_at=?
                        WHERE id=? AND {_CLAIMABLE}
                        """,
                        (owner, lease_until, now_text, now_text, data["id"], now_text, now_text),
                    )
                    if updated.rowcount:
                        data.update(
                            status="running",
                            lease_owner=owner,
                            lease_expires_at=lease_until,
                            started_at=data.get("started_at") or now_text,
                        )
                        claimed.append(self.serialize(data))
                raw.commit()
                return claimed
            except Exception:
                raw.rollback()
                raise

    @staticmethod
    def _owned(job_id: str, owner: str, now: str):
        return (
            (ProcessingJob.id == job_id)
            & (ProcessingJob.status == "running")
            & (ProcessingJob.lease_owner == owner)
            & (ProcessingJob.lease_expires_at > now)
        )

    def renew(self, conn, jobs: Iterable[dict]) -> None:
        """Extend live claims in the heartbeat transaction, never revive expired ones."""
        now = datetime.now(timezone.utc).replace(microsecond=0)
        until = (now + timedelta(seconds=DEFAULT_LEASE_SECONDS)).isoformat()
        for job in jobs:
            conn.execute(
                update(ProcessingJob)
                .where(self._owned(job["id"], job["lease_owner"], now.isoformat()))
                .values(lease_expires_at=until)
            )

    def complete(self, job_id: str, *, owner: str) -> bool:
        with self.database.write_transaction() as conn:
            conn.exec_driver_sql("BEGIN IMMEDIATE")
            now = utc_now_text()
            result = conn.execute(
                update(ProcessingJob)
                .where(self._owned(job_id, owner, now))
                .values(status="complete", finished_at=now, updated_at=now,
                        lease_owner=None, lease_expires_at=None, error_message=None)
            )
            return result.rowcount == 1

    def fail(self, job_id: str, error: str, *, owner: str) -> str:
        """Check ownership and apply backoff under the same SQLite write lock."""
        with self.database.session(write=True) as session:
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
            now = datetime.now(timezone.utc).replace(microsecond=0)
            job = session.scalar(select(ProcessingJob).where(self._owned(job_id, owner, now.isoformat())))
            if job is None:
                return "lost"
            job.attempts += 1
            job.error_message = (error or "Unknown processing error")[:2000]
            job.lease_owner = None
            job.lease_expires_at = None
            job.updated_at = now.isoformat()
            if job.attempts >= job.max_attempts:
                job.status = "failed"
                job.finished_at = now.isoformat()
            else:
                delays = (30, 360, 1440)
                minutes = delays[min(job.attempts - 1, len(delays) - 1)]
                job.status = "retry"
                job.run_after = (now + timedelta(minutes=minutes)).isoformat()
            return job.status

    def list_for_resource(self, resource_id: str) -> list[dict]:
        with self.database.session(write=False) as session:
            jobs = list(
                session.scalars(
                    select(ProcessingJob)
                    .where(ProcessingJob.resource_id == resource_id)
                    .order_by(ProcessingJob.created_at.desc())
                )
            )
            return [self.serialize(job) for job in jobs]

    def get(self, job_id: str) -> dict | None:
        with self.database.session(write=False) as session:
            job = session.get(ProcessingJob, job_id)
            return self.serialize(job) if job is not None else None

    def list_active(self, job_type: str) -> list[dict]:
        """Read durable work so a new page can reconnect without queueing it."""
        with self.database.session(write=False) as session:
            jobs = session.scalars(
                select(ProcessingJob)
                .where(ProcessingJob.job_type == job_type,
                       ProcessingJob.status.in_(['pending', 'retry', 'running']))
                .order_by(ProcessingJob.priority, ProcessingJob.created_at, ProcessingJob.id)
                .limit(100)
            )
            return [self.serialize(job) for job in jobs]

    def counts(self) -> dict[str, int]:
        with self.database.session(write=False) as session:
            rows = session.execute(
                select(ProcessingJob.status, func.count(ProcessingJob.id)).group_by(
                    ProcessingJob.status
                )
            )
            return {status: int(count) for status, count in rows}


__all__ = ["DEFAULT_JOB_PRIORITIES", "JobQueue"]
