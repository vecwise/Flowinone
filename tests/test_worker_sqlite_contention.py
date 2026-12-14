"""Real independent SQLite writers must not terminate the worker or repeat jobs."""

import sqlite3
import threading
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import event

from src.flowinone.catalog.locking import database_is_locked
from src.flowinone.resource_library.database import ResourceDatabase
from src.flowinone.resource_library.jobs import RETIRED_EAGLE_CAST_JOB
from src.flowinone.resource_library.worker import ResourceWorker


def make_worker(tmp_path, *, short_busy_timeout=True):
    database = ResourceDatabase(tmp_path / 'worker.db')
    worker = ResourceWorker(database, max_workers=1)
    job = worker.queue.queue('fetch_metadata', resource_id=None)
    if short_busy_timeout:
        # Exercise actual SQLite BUSY without spending the production 30-second wait.
        event.listen(database.engine, 'connect', lambda connection, _: connection.execute('PRAGMA busy_timeout=20'))
        database.engine.dispose()
    return worker, job


def start_worker(worker):
    results, errors = [], []

    def run():
        try:
            results.append(worker.run_until_idle(max_jobs=1))
        except Exception as exc:
            errors.append(exc)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread, results, errors


def watch_busy(monkeypatch, queue, method, blocked, *, before_call=None):
    original = getattr(queue, method)

    def call(*args, **kwargs):
        if before_call is not None:
            before_call()
        try:
            return original(*args, **kwargs)
        except Exception as exc:
            if database_is_locked(exc):
                blocked.set()
            raise

    monkeypatch.setattr(queue, method, call)


@pytest.mark.parametrize('stop_while_locked', [False, True])
def test_claim_recovers_from_another_sqlite_writer_and_can_stop(tmp_path, monkeypatch, stop_while_locked):
    worker, job = make_worker(tmp_path)
    processed = []
    monkeypatch.setattr(worker.enrichment, 'process_job', lambda claimed: processed.append(claimed['id']))
    ready_to_claim, writer_ready, blocked = threading.Event(), threading.Event(), threading.Event()

    def wait_for_writer():
        ready_to_claim.set()
        assert writer_ready.wait(5), 'independent writer did not acquire the lock'

    watch_busy(monkeypatch, worker.queue, 'claim', blocked, before_call=wait_for_writer)
    holder = sqlite3.connect(worker.database.path)
    thread, results, errors = start_worker(worker)
    try:
        assert ready_to_claim.wait(5), 'worker did not reach claim after startup'
        holder.execute('BEGIN IMMEDIATE')
        writer_ready.set()
        assert blocked.wait(5), 'worker did not encounter the independent writer'
        assert thread.is_alive()
        if stop_while_locked:
            worker.stop()
            thread.join(2)
            assert not thread.is_alive(), 'backoff ignored the stop request'
        else:
            holder.rollback()
            thread.join(5)
            assert not thread.is_alive()
            assert processed == [job['id']]
            assert worker.queue.get(job['id'])['status'] == 'complete'
        assert not errors
        assert results == ([0] if stop_while_locked else [1])
    finally:
        worker.stop()
        holder.rollback()
        holder.close()
        writer_ready.set()
        thread.join(5)
        worker.database.dispose()


def test_startup_cleanup_can_stop_while_an_independent_writer_holds_the_lock(tmp_path, monkeypatch):
    worker, job = make_worker(tmp_path, short_busy_timeout=False)
    retired = worker.queue.queue(RETIRED_EAGLE_CAST_JOB, resource_id=None)
    with worker.database.engine.connect() as conn:
        busy_timeout = conn.exec_driver_sql('PRAGMA busy_timeout').scalar_one()
    blocked = threading.Event()
    watch_busy(monkeypatch, worker.queue, 'cancel_retired_eagle_cast', blocked)
    holder = sqlite3.connect(worker.database.path)
    holder.execute('BEGIN IMMEDIATE')
    thread, results, errors = start_worker(worker)
    try:
        assert blocked.wait(5), 'startup cleanup did not observe the independent writer'
        worker.stop()
        thread.join(2)
        assert not thread.is_alive(), 'startup cleanup ignored the stop request'
        assert holder.in_transaction
        assert not errors
        assert results == [0]
        holder.rollback()
        assert worker.queue.get(retired['id'])['status'] == 'pending'
        assert worker.queue.get(job['id'])['status'] == 'pending'
        with worker.database.engine.connect() as conn:
            assert conn.exec_driver_sql('PRAGMA busy_timeout').scalar_one() == busy_timeout
    finally:
        worker.stop()
        holder.rollback()
        holder.close()
        thread.join(5)
        worker.database.dispose()


@pytest.mark.parametrize('outcome', ['complete', 'fail'])
def test_acknowledgement_retries_without_repeating_the_job(tmp_path, monkeypatch, outcome):
    worker, job = make_worker(tmp_path)
    ready, finish, blocked = threading.Event(), threading.Event(), threading.Event()
    processed = []

    def process(claimed):
        processed.append(claimed['id'])
        ready.set()
        assert finish.wait(5)
        if outcome == 'fail':
            raise ValueError('original processing failure')

    monkeypatch.setattr(worker.enrichment, 'process_job', process)
    watch_busy(monkeypatch, worker.queue, outcome, blocked)
    thread, results, errors = start_worker(worker)
    holder = sqlite3.connect(worker.database.path)
    try:
        assert ready.wait(5)
        holder.execute('BEGIN IMMEDIATE')
        finish.set()
        assert blocked.wait(5)
        assert thread.is_alive()
        holder.rollback()
        thread.join(5)
        assert not thread.is_alive()
        assert not errors
        assert results == [1]
        assert processed == [job['id']]
        recorded = worker.queue.get(job['id'])
        assert recorded['status'] == ('complete' if outcome == 'complete' else 'retry')
        assert recorded['attempts'] == (0 if outcome == 'complete' else 1)
        if outcome == 'fail':
            assert recorded['error_message'] == 'original processing failure'
    finally:
        finish.set()
        holder.rollback()
        holder.close()
        worker.stop()
        thread.join(5)
        worker.database.dispose()


def test_non_contention_database_errors_are_not_retried(tmp_path, monkeypatch):
    worker, _job = make_worker(tmp_path)

    def broken_claim(*args, **kwargs):
        raise sqlite3.OperationalError('no such table: processing_jobs')

    monkeypatch.setattr(worker.queue, 'claim', broken_claim)
    with pytest.raises(sqlite3.OperationalError, match='no such table'):
        worker.run_until_idle()
    worker.database.dispose()


@pytest.mark.parametrize('outcome', ['complete', 'fail'])
def test_late_worker_cannot_overwrite_reclaimed_job(tmp_path, monkeypatch, outcome):
    from src.flowinone.resource_library.service import ResourceService

    worker = ResourceWorker(ResourceDatabase(tmp_path / 'worker.db'))
    queue = worker.queue
    try:
        service = ResourceService(worker.database, link_thumbnail_cache=False)
        resource = service.create_url('https://example.org/lease', enqueue=False)['resource']
        job = queue.queue('fetch_metadata', resource_id=resource['id'])
        old = queue.claim('first')[0]
        with worker.database.write_transaction() as conn:
            conn.exec_driver_sql("UPDATE processing_jobs SET lease_expires_at='2000-01-01'")
        current = queue.claim('second')[0]

        def finish(claimed):
            if outcome == 'fail':
                raise RuntimeError('late failure')

        monkeypatch.setattr(worker.enrichment, 'process_job', finish)
        worker._process(old)
        assert service.repository.get(resource['id'])['enrichment_status'] == resource['enrichment_status']
        row = queue.get(job['id'])
        assert (row['status'], row['lease_owner'], row['attempts']) == ('running', current['lease_owner'], 0)
    finally:
        worker.database.dispose()


def test_worker_renews_live_claims_and_fences_same_process_retries(tmp_path):
    worker, job = make_worker(tmp_path)
    queue = worker.queue
    try:
        old, = worker._claim(1)
        short_lease = (datetime.now(timezone.utc) + timedelta(seconds=30)).isoformat()
        with worker.database.write_transaction() as conn:
            conn.exec_driver_sql("UPDATE processing_jobs SET lease_expires_at=?", (short_lease,))
        worker._heartbeat([old])
        assert queue.get(job['id'])['lease_expires_at'] > short_lease
        assert not worker._claim(1)
        with worker.database.write_transaction() as conn:
            conn.exec_driver_sql("UPDATE processing_jobs SET lease_expires_at='2000-01-01'")
        worker._last_heartbeat = 0
        worker._heartbeat([old])
        assert not queue.complete(job['id'], owner=old['lease_owner'])
        current, = worker._claim(1)
        assert current['lease_owner'] != old['lease_owner']
        assert queue.fail(job['id'], 'late', owner=old['lease_owner']) == 'lost'
        assert queue.complete(job['id'], owner=current['lease_owner'])
    finally:
        worker.database.dispose()
