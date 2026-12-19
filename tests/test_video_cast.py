"""Exercise database-only performer edits and recovery from legacy Eagle notes."""

import hashlib
import json
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from threading import Thread

import pytest
from bs4 import BeautifulSoup
from sqlalchemy import text
from werkzeug.serving import make_server

from src.eagle_api.client import EagleClient
from src.eagle_api.models import EaglePage
from src.flowinone.app import create_app
from src.flowinone.catalog import eagle_sync
from src.flowinone.catalog.aliases import AliasService
from src.flowinone.catalog.artifacts import PersonService
from src.flowinone.catalog.sync import CatalogSyncService
from src.flowinone.catalog.video_cast import CAST_MARKER, VideoCastService
from src.flowinone.resource_library.database import backup_database_if_due, get_resource_database
from src.flowinone.resource_library.jobs import RETIRED_EAGLE_CAST_JOB, JobQueue
from src.flowinone.resource_library.settings import get_resource_settings
from src.flowinone.resource_library.worker import ResourceWorker


@pytest.fixture
def cast_library(tmp_path, automatic_local):
    path = tmp_path / "data" / "flowinone.sqlite3"
    database = get_resource_database(path)
    app = create_app({"TESTING": True, "FLOWINONE_RESOURCE_DB_PATH": str(path)})
    sync = CatalogSyncService(database)
    with database.write_transaction() as conn:
        ids = {
            key: sync._upsert(
                conn, identity_key=f"{source}:{key}", source_kind=source, source_key=key,
                item_type="bookmark" if source == "bookmarks" else "video",
                title=title, detail_uri=f"/watch-source/{key}",
                original_url=f"https://www.youtube.com/watch?v={key:0>11}" if source == "bookmarks" else "",
            )
            for key, source, title in (
                ("first", "local", "First film"), ("second", "bookmarks", "Second film"),
                ("different", "local", "Different actor film"),
            )
        }
    return app, database, ids


def test_backup_to_external_directory_and_restore_with_cast(tmp_path, monkeypatch, cast_library):
    app, database, ids = cast_library
    monkeypatch.setenv("FLOWINONE_DATA_DIR", str(database.path.parent))
    monkeypatch.delenv("FLOWINONE_DB_BACKUP_DIR", raising=False)
    get_resource_settings.cache_clear()
    try:
        VideoCastService(database).edit(ids["first"], "create", name="Stage name")
        runner = app.test_cli_runner()
        inside = runner.invoke(args=["resources-db-backup", "--directory", str(database.path.parent / "inner")])
        assert inside.exit_code == 1 and "data" in inside.output
        backup_result = runner.invoke(args=["resources-db-backup"])
        assert backup_result.exit_code == 0, backup_result.output
        backup = Path(backup_result.output.strip().removeprefix("backup="))
        assert backup.parent == tmp_path / "data-backups"
        first = backup_database_if_due(database.path)
        assert first.parent == backup.parent
        assert backup_database_if_due(database.path) is None
        os.utime(first, (1, 1))
        second = backup_database_if_due(database.path)
        assert second != first
        os.utime(second, (2, 2))
        assert backup_database_if_due(database.path) == first
        assert backup.is_file()
        assert runner.invoke(args=["resources-db-restore", str(backup)]).exit_code == 1
        restored = tmp_path / "rebuilt" / "flowinone.sqlite3"
        result = runner.invoke(args=["resources-db-restore", str(backup), "--to", str(restored)])
        assert result.exit_code == 0, result.output
        with closing(sqlite3.connect(restored)) as conn:
            assert conn.execute("PRAGMA integrity_check").fetchone() == ("ok",)
            actor = VideoCastService(database).for_item(ids["first"])[0]
            assert conn.execute("""SELECT p.id,p.display_name FROM people p
                JOIN item_people ip ON ip.person_id=p.id WHERE ip.catalog_item_id=?""",
                (ids["first"],)).fetchone() == (actor["id"], actor["name"])
        invalid = tmp_path / "bad.sqlite3"
        invalid.write_text("not a database")
        rejected = tmp_path / "rejected.sqlite3"
        assert runner.invoke(args=["resources-db-restore", str(invalid), "--to", str(rejected)]).exit_code == 1
        assert not rejected.exists()
    finally:
        get_resource_settings.cache_clear()


def test_eagle_cast_confirmation_only_changes_the_database(tmp_path, monkeypatch):
    database = get_resource_database(tmp_path / "original.sqlite3")
    identity = "cast-eagle-library"
    source = {"identity": identity, "version": "snapshot"}
    signature = hashlib.sha256(identity.encode()).hexdigest()
    original = '  {"metadata": {"actors": ["Original credit"]}} \n'
    previous = {"id": "a" * 32, "name": "既有演員"}
    annotations = {"eagle-first": original + CAST_MARKER + json.dumps([previous]),
                   "eagle-second": "Original free text\n"}
    unchanged = annotations.copy()

    def page(offset=0, limit=500):
        items = [
            {"id": key, "name": key, "media_type": "video", "ext": "mp4",
             "description": note, "tags": [], "folders": []}
            for key, note in annotations.items()
        ]
        return EaglePage(items=items[offset:offset + limit], offset=offset, limit=limit, total=len(items))

    monkeypatch.setattr(eagle_sync, "get_eagle_catalog_source", lambda **_: source)
    monkeypatch.setattr(eagle_sync, "get_eagle_catalog_folders", lambda **_: (signature, {}))
    monkeypatch.setattr(eagle_sync, "get_eagle_catalog_page", page)
    monkeypatch.setattr(EagleClient, "update_item", lambda *_args, **_kwargs: pytest.fail("Attempted an Eagle write"))
    sync = CatalogSyncService(database)
    assert sync.sync(("eagle",))["eagle"]["count"] == 2
    with database.engine.connect() as conn:
        ids = dict(conn.execute(text("SELECT source_key,catalog_item_id FROM catalog_origins")).tuples().all())

    service = VideoCastService(database)
    assert service.for_item(ids["eagle-first"]) == [previous]
    service.edit(ids["eagle-first"], "create", name="演員甲")
    actor = next(row for row in service.for_item(ids["eagle-first"]) if row["name"] == "演員甲")
    service.edit(ids["eagle-second"], "add", person_id=actor["id"])
    PersonService(database).rename(actor["id"], "新藝名")
    assert service.for_item(ids["eagle-second"]) == [{"id": actor["id"], "name": "新藝名"}]
    person_service = PersonService(database)
    another = person_service.create("演員乙")
    person_service.link(another["id"], ids["eagle-first"])
    assert any(row["id"] == another["id"] for row in service.for_item(ids["eagle-first"]))
    service.edit(ids["eagle-first"], "remove", person_id=previous["id"])
    assert sync.sync(("eagle",), full_rescan=True)["eagle"]["count"] == 2
    assert all(row["id"] != previous["id"] for row in service.for_item(ids["eagle-first"]))
    assert annotations == unchanged
    with database.engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM processing_jobs WHERE job_type=:type"),
                            {"type": RETIRED_EAGLE_CAST_JOB}).scalar_one() == 0


def test_worker_cancels_legacy_eagle_cast_jobs_before_claiming(monkeypatch, tmp_path):
    database = get_resource_database(tmp_path / "legacy-cast.sqlite3")
    monkeypatch.setattr(EagleClient, "update_item", lambda *_args, **_kwargs: pytest.fail("Attempted an Eagle write"))
    queue = JobQueue(database)
    jobs = {status: queue.queue(RETIRED_EAGLE_CAST_JOB, resource_id=None, input_hash=status)["id"]
            for status in ("pending", "retry", "running", "failed", "complete")}
    with database.write_transaction() as conn:
        for status, job_id in jobs.items():
            conn.execute(text("""UPDATE processing_jobs SET status=:status,run_after=:future,
                lease_owner=:owner,lease_expires_at=:lease WHERE id=:id"""),
                {"status": status, "id": job_id, "future": "2999-01-01",
                 "owner": "old-worker" if status == "running" else None,
                 "lease": "2999-01-01" if status == "running" else None})

    worker = ResourceWorker(database, max_workers=1)
    assert worker.run_until_idle() == 0
    for status, job_id in jobs.items():
        job = queue.get(job_id)
        assert job["status"] == ("complete" if status == "complete" else "cancelled")
        assert job["lease_owner"] is None and job["lease_expires_at"] is None
    late = queue.queue(RETIRED_EAGLE_CAST_JOB, resource_id=None, input_hash="older-client")
    worker._process(late)
    assert queue.get(late["id"])["status"] == "cancelled"


def test_performer_links_use_id_even_with_a_name_alias(cast_library):
    app, database, ids = cast_library
    service = VideoCastService(database)
    service.edit(ids["first"], "create", name="Alex")
    actor = service.for_item(ids["first"])[0]
    service.edit(ids["second"], "add", person_id=actor["id"])
    service.edit(ids["different"], "create", name="Alex")
    AliasService(database).save("people", "Alex", "Alex Lee")
    client = app.test_client()
    watch = client.get(f'/watch/{ids["first"]}/?mode=general')
    page = BeautifulSoup(watch.data, "html.parser")
    link = page.select_one(f'[data-performer="{actor["id"]}"]')
    assert link.text == "Alex"
    assert f'performer%3A{actor["id"]}' in link["href"]
    results = client.get(link["href"])
    assert results.status_code == 200
    cards = BeautifulSoup(results.data, "html.parser").select("[data-navigator-item]")
    assert {card["data-navigator-item"] for card in cards} == {ids["first"], ids["second"]}


@pytest.mark.parametrize("width", [1280, 1440])
def test_video_cast_editor_with_mouse_and_keyboard(cast_library, width):
    playwright = pytest.importorskip("playwright.sync_api")
    app, _, ids = cast_library
    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"

    try:
        with playwright.sync_playwright() as runtime:
            browser = runtime.chromium.launch(channel="chrome", headless=True)
            page = browser.new_page(viewport={"width": width, "height": 900})
            expect = playwright.expect
            page.goto(f'{base}/watch/{ids["first"]}/?mode=general', wait_until="domcontentloaded")
            metadata = page.locator('.video-metadata > summary')
            metadata.click()
            expect(page.get_by_text("尚未確認")).to_be_visible()
            metadata.press("Enter")
            expect(page.get_by_text("尚未確認")).to_be_hidden()
            metadata.click()
            expect(page.get_by_text("尚未確認")).to_be_visible()
            page.get_by_role("link", name="編輯演員").click()
            name = page.get_by_label("新演員名稱")
            name.fill("巡演林")
            name.press("Enter")
            expect(page.get_by_role("link", name="巡演林", exact=True)).to_be_visible()

            page.goto(f'{base}/watch/{ids["second"]}/?mode=general', wait_until="domcontentloaded")
            metadata.press("Enter")
            page.get_by_role("link", name="編輯演員").press("Enter")
            picker = page.get_by_label("現有演員", exact=True)
            picker.select_option(index=1)
            page.get_by_role("button", name="確認加入").press("Enter")
            link = page.get_by_role("link", name="巡演林", exact=True)
            expect(link).to_be_visible()
            assert page.locator("#video-cast").evaluate("(node) => node.scrollWidth <= node.clientWidth")
            link.press("Enter")
            expect(page.locator("[data-navigator-item]")).to_have_count(2)
    finally:
        server.shutdown()
        thread.join(timeout=5)
