"""Contracts for opt-in Catalog source change detection."""

from __future__ import annotations

import json
import sys
from datetime import datetime, timedelta, timezone
from threading import Thread
from time import monotonic, sleep

import pytest
from sqlalchemy import text

from src.flowinone.catalog import watch
from src.flowinone.catalog.service import CatalogSyncService
from src.flowinone.catalog.watch import CatalogSourceWatcher
from src.flowinone.resource_library.database import get_resource_database
from src.flowinone.resource_library.jobs import JobQueue
from src.flowinone.resource_library.worker import ResourceWorker


def test_unchanged_polls_only_persist_at_observation_checkpoint(tmp_path, monkeypatch):
    class Clock(datetime):
        current = datetime(2026, 11, 22, tzinfo=timezone.utc)

        @classmethod
        def now(cls, tz=None):
            return cls.current.astimezone(tz)

    monkeypatch.setattr(watch, "datetime", Clock)
    database = get_resource_database(tmp_path / "watch-checkpoint.db")
    signature = "first"
    watcher = CatalogSourceWatcher(
        database, signatures={"bookmarks": lambda: signature}, debounce_seconds=0
    )
    watcher.set_enabled(True)
    baseline = watcher.process_once()

    for _ in range(3):
        Clock.current += timedelta(seconds=30)
        assert watcher.process_once() == baseline
        assert watcher.status() == baseline

    Clock.current += timedelta(seconds=30)
    checkpoint = watcher.process_once()
    assert checkpoint["last_checked_at"] == Clock.current.isoformat()
    assert watcher.status() == checkpoint
    assert JobQueue(database).counts() == {}

    Clock.current += timedelta(seconds=30)
    signature = "second"
    changed = watcher.process_once()
    assert changed["sources"]["bookmarks"]["state"] == "queued"
    assert changed["last_checked_at"] == Clock.current.isoformat()
    assert watcher.status() == changed


def test_watcher_baselines_then_queues_one_debounced_source_change(tmp_path):
    database = get_resource_database(tmp_path / "watch.db")
    observed = {"bookmarks": "first"}
    watcher = CatalogSourceWatcher(
        database,
        signatures={"bookmarks": lambda: observed["bookmarks"]},
        debounce_seconds=0,
    )
    watcher.set_enabled(True)

    baseline = watcher.process_once()
    assert baseline["sources"]["bookmarks"]["state"] == "watching"
    assert JobQueue(database).counts() == {}

    observed["bookmarks"] = "second"
    changed = watcher.process_once()
    state = changed["sources"]["bookmarks"]
    assert state["state"] == "queued"
    assert state["job_status"] == "pending"

    # Re-observing the same signature must reuse the durable queue key rather
    # than schedule a second competing projection.
    watcher.process_once()
    with database.engine.connect() as conn:
        jobs = list(
            conn.execute(
                text("SELECT payload_json FROM processing_jobs WHERE job_type='catalog_sync'")
            ).scalars()
        )
    assert len(jobs) == 1
    assert json.loads(jobs[0]) == {
        "full_rescan": False,
        "source_signature": "second",
        "sources": ["bookmarks"],
        "trigger": "source_watcher",
    }


def test_watcher_can_be_disabled_without_calling_source_providers(tmp_path):
    database = get_resource_database(tmp_path / "watch-disabled.db")
    calls = 0

    def signature():
        nonlocal calls
        calls += 1
        return "one"

    watcher = CatalogSourceWatcher(database, signatures={"bookmarks": signature})
    watcher.set_enabled(False)
    status = watcher.process_once()

    assert status["enabled"] is False
    assert calls == 0
    assert status["sources"]["bookmarks"] == {}


def test_watcher_marks_unavailable_sources_without_queueing(tmp_path):
    database = get_resource_database(tmp_path / "watch-unavailable.db")
    watcher = CatalogSourceWatcher(
        database,
        signatures={"bookmarks": lambda: None},
    )
    watcher.set_enabled(True)

    status = watcher.process_once()
    assert status["sources"]["bookmarks"]["state"] == "unavailable"
    assert JobQueue(database).counts() == {}


def test_watcher_observation_cannot_overwrite_a_concurrent_pause(tmp_path):
    database = get_resource_database(tmp_path / "watch-pause.db")

    def signature():
        settings.set_enabled(False)
        return "baseline"

    settings = CatalogSourceWatcher(database, signatures={})
    watcher = CatalogSourceWatcher(database, signatures={"bookmarks": signature})
    settings.set_enabled(True)
    watcher.process_once()
    assert not settings.status()["enabled"]


def test_local_watch_job_reindexes_before_incremental_catalog_sync(monkeypatch, tmp_path):
    database = get_resource_database(tmp_path / "watch-local-job.db")
    calls = []
    monkeypatch.setattr(
        "src.file_handler.item_db.update_item_database",
        lambda: calls.append("index") or {"errors": []},
    )
    monkeypatch.setattr(
        CatalogSyncService,
        "sync",
        lambda _service, sources, full_rescan=False: calls.append(
            (tuple(sources), full_rescan)
        )
        or {"local": {"status": "complete", "count": 1}},
    )
    JobQueue(database).queue(
        "catalog_sync",
        resource_id=None,
        payload={"sources": ["local"], "refresh_local_index": True},
        input_hash="watch-local",
    )

    assert ResourceWorker(database, max_workers=1).run_until_idle(max_jobs=1) == 1
    assert calls == ["index", (("local",), False)]


def _wait_for(predicate, timeout=8):
    deadline = monotonic() + timeout
    while monotonic() < deadline:
        if result := predicate():
            return result
        sleep(0.05)
    pytest.fail("timed out waiting for source watcher")


@pytest.mark.skipif(sys.platform != "darwin", reason="requires native macOS FSEvents")
def test_macos_local_events_debounce_and_replay_while_other_sources_poll(monkeypatch, tmp_path):
    from src.file_handler import item_db

    root = tmp_path / "media"
    tagged = root / "#test"
    tagged.mkdir(parents=True)
    database = get_resource_database(tmp_path / "catalog.db")
    calls = []

    def polled(source):
        calls.append(source)
        return source

    def no_tree_scan(_root):
        pytest.fail("the macOS watcher scanned the Local directory tree")

    monkeypatch.setattr(watch, "DB_route_external", str(root))
    monkeypatch.setattr(watch, "_local_root_signature", no_tree_scan)
    monkeypatch.setattr(watch, "_eagle_signature", lambda: polled("eagle"))
    monkeypatch.setattr(watch, "_file_signature", lambda _path: polled("bookmarks"))
    monkeypatch.setattr(watch, "_resource_signature", lambda _db: polled("resources"))
    monkeypatch.setattr("src.file_handler.item_db.DB_route_external", str(root))
    monkeypatch.setattr("src.file_handler.item_db.ITEM_DB_PATH", str(tmp_path / "items.db"))
    untouched = root / "unrelated.jpg"
    untouched.touch()
    CatalogSyncService(database).refresh_sources(("local",), refresh_local_index=True)
    with database.engine.begin() as conn:
        conn.execute(text("UPDATE catalog_origins SET last_seen_at='untouched' WHERE source_path='unrelated.jpg'"))

    def no_full_scan(*_args, **_kwargs):
        pytest.fail("file events must not trigger a full Local scan or projection")

    monkeypatch.setattr(item_db, "update_item_database", no_full_scan)
    monkeypatch.setattr(item_db, "iter_tagged_items", no_full_scan)
    monkeypatch.setattr(CatalogSyncService, "_sync_local", no_full_scan)

    def jobs():
        with database.engine.connect() as conn:
            return list(conn.execute(text("SELECT payload_json FROM processing_jobs ORDER BY created_at")).scalars())

    watcher = CatalogSourceWatcher(database, poll_interval_seconds=30, debounce_seconds=1)
    watcher.set_enabled(True)
    thread = Thread(target=watcher.run_forever)
    thread.start()
    try:
        _wait_for(lambda: watcher.status()["sources"]["local"].get("state") == "watching")
        assert watcher.status()["local_detection"] == "events"
        assert calls == ["eagle", "bookmarks", "resources"]
        assert not jobs()
        (tagged / ".DS_Store").touch()
        sleep(0.45)
        assert not jobs()
        original = tagged / "one.jpg"
        original.touch()
        _wait_for(lambda: watcher.status()["sources"]["local"].get("state") == "changed")
        renamed = tagged / "renamed.jpg"
        original.rename(renamed)
        (tagged / "two.jpg").touch()
        _wait_for(jobs)
        assert len(jobs()) == 1
        payload = json.loads(jobs()[0])
        assert payload["sources"] == ["local"]
        assert payload["refresh_local_index"] is True
        assert payload["full_rescan"] is False
        assert payload["local_delta"] == {
            "root": str(root), "paths": {"#test/one.jpg": False, "#test/renamed.jpg": False, "#test/two.jpg": False},
        }
        assert calls == ["eagle", "bookmarks", "resources"]
        assert ResourceWorker(database, max_workers=1).run_until_idle(max_jobs=1) == 1
        with database.engine.connect() as conn:
            names = conn.execute(text("SELECT title FROM catalog_items ORDER BY title")).scalars().all()
            assert conn.execute(text(
                "SELECT last_seen_at FROM catalog_origins WHERE source_path='unrelated.jpg'"
            )).scalar_one() == "untouched"
        assert names == ["renamed.jpg", "two.jpg", "unrelated.jpg"]
    finally:
        watcher.stop()
        thread.join(3)
    assert not thread.is_alive()


    renamed.unlink()
    restarted = CatalogSourceWatcher(database, poll_interval_seconds=30, debounce_seconds=1)
    thread = Thread(target=restarted.run_forever)
    thread.start()
    try:
        _wait_for(lambda: len(jobs()) == 2)
        assert calls == ["eagle", "bookmarks", "resources"] * 2
        assert ResourceWorker(database, max_workers=1).run_until_idle(max_jobs=1) == 1
        with database.engine.connect() as conn:
            active = conn.execute(text("""
                SELECT i.title FROM catalog_origins o JOIN catalog_items i ON i.id=o.catalog_item_id
                WHERE o.source_kind='local' AND o.stale=0 ORDER BY i.title
            """)).scalars().all()
        assert active == ["two.jpg", "unrelated.jpg"]
    finally:
        restarted.stop()
        thread.join(3)
    assert not thread.is_alive()


@pytest.mark.skipif(sys.platform != "darwin", reason="requires native macOS FSEvents")
def test_macos_missing_root_waits_to_reconcile_until_replaced(tmp_path):
    from src.flowinone.catalog.local_events import MacLocalEvents

    root = tmp_path / "media"
    root.mkdir()
    database = get_resource_database(tmp_path / "catalog.db")
    events = MacLocalEvents(str(root), database.path)
    watcher = CatalogSourceWatcher(database, signatures={}, local_events=events, debounce_seconds=0)
    watcher.set_enabled(True)
    try:
        assert watcher.process_once()["sources"]["local"]["state"] == "watching"
        root.rename(tmp_path / "moved")
        assert watcher.process_once()["sources"]["local"]["state"] == "unavailable"
        assert JobQueue(database).counts() == {}
        root.mkdir()
        assert watcher.process_once()["sources"]["local"]["state"] == "queued"
        watcher.process_once()
        assert JobQueue(database).counts() == {"pending": 1}
    finally:
        events.close()


@pytest.mark.skipif(sys.platform != "darwin", reason="requires native macOS FSEvents")
def test_macos_coalesced_subtree_stays_scoped_but_dropped_events_request_full_scan(tmp_path):
    from src.flowinone.catalog.local_events import MacLocalEvents, _DROPPED, _MUST_SCAN

    root = tmp_path / "media"
    root.mkdir()
    database = get_resource_database(tmp_path / "catalog.db")
    events = MacLocalEvents(str(root), database.path)
    watcher = CatalogSourceWatcher(database, signatures={}, local_events=events, debounce_seconds=0)
    watcher.set_enabled(True)
    try:
        watcher.process_once()
        events._record(str(root.resolve() / "subtree"), _MUST_SCAN, events.cursor + 1)
        scoped = watcher.process_once()["sources"]["local"]
        job = JobQueue(database).get(scoped["job_id"])["payload"]
        assert job["local_delta"]["paths"] == {"subtree": True}
        events._record(str(root.resolve()), _DROPPED | _MUST_SCAN, events.cursor + 1)
        lost = watcher.process_once()["sources"]["local"]
        job = JobQueue(database).get(lost["job_id"])["payload"]
        assert job["full_rescan"] is True and "local_delta" not in job
    finally:
        events.close()
