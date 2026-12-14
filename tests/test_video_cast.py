"""Exercise stable performer links, Eagle write-back, and database recovery."""

import hashlib
import os
import sqlite3
from contextlib import closing
from pathlib import Path
from threading import Thread

import pytest
from bs4 import BeautifulSoup
from sqlalchemy import text
from werkzeug.serving import make_server

from src.eagle_api.models import EaglePage
from src.flowinone.app import create_app
from src.flowinone.catalog import eagle_cast, eagle_sync
from src.flowinone.catalog.aliases import AliasService
from src.flowinone.catalog.artifacts import PersonService
from src.flowinone.catalog.sync import CatalogSyncService
from src.flowinone.catalog.video_cast import CAST_JOB, VideoCastService, merge_cast_note, split_cast_note
from src.flowinone.resource_library.database import backup_database_if_due, get_resource_database
from src.flowinone.resource_library.settings import get_resource_settings
from src.flowinone.resource_library.worker import ResourceWorker


@pytest.fixture
def cast_library(tmp_path):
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
            actor = VideoCastService(database).details(ids["first"])["cast"][0]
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


def test_eagle_write_retry_preserves_original_note_and_clean_sync_recovers_ids(tmp_path, monkeypatch):
    database = get_resource_database(tmp_path / "original.sqlite3")
    identity = "cast-eagle-library"
    source = {"identity": identity, "version": "snapshot"}
    signature = hashlib.sha256(identity.encode()).hexdigest()
    original = '  {"metadata": {"actors": ["Original credit"]}} \n'
    annotations = {"eagle-first": original, "eagle-second": "Original free text\n"}
    updates = []
    observed_source = {"identity": "different-library"}

    def page(offset=0, limit=500):
        items = [
            {"id": key, "name": key, "media_type": "video", "ext": "mp4",
             "description": note, "tags": [], "folders": []}
            for key, note in annotations.items()
        ]
        return EaglePage(items=items[offset:offset + limit], offset=offset, limit=limit, total=len(items))

    def update(item_id, note):
        updates.append(item_id)
        annotations[item_id] = note
        return {"status": "success"}

    monkeypatch.setattr(eagle_sync, "get_eagle_catalog_source", lambda **_: source)
    monkeypatch.setattr(eagle_sync, "get_eagle_catalog_folders", lambda **_: (signature, {}))
    monkeypatch.setattr(eagle_sync, "get_eagle_catalog_page", page)
    monkeypatch.setattr(eagle_cast, "get_eagle_catalog_source", lambda **_: observed_source)
    monkeypatch.setattr(eagle_cast.eagle, "EAGLE_get_item_info", lambda key: {
        "status": "success", "data": {"id": key, "annotation": annotations[key]},
    })
    monkeypatch.setattr(eagle_cast.eagle, "EAGLE_update_item_annotation", update)
    sync = CatalogSyncService(database)
    assert sync.sync(("eagle",))["eagle"]["count"] == 2
    with database.engine.connect() as conn:
        ids = dict(conn.execute(text("SELECT source_key,catalog_item_id FROM catalog_origins")).tuples().all())

    service = VideoCastService(database)
    service.edit(ids["eagle-first"], "create", name="演員甲")
    actor = service.details(ids["eagle-first"])["cast"][0]
    service.edit(ids["eagle-second"], "add", person_id=actor["id"])
    worker = ResourceWorker(database, max_workers=1)
    assert worker.run_until_idle(max_jobs=2) == 2
    assert not updates
    assert service.details(ids["eagle-first"])["status"] == "retry"

    observed_source.update(source)
    for item_id in ids.values():
        service.edit(item_id, "retry")
    assert worker.run_until_idle(max_jobs=2) == 2
    assert sorted(updates) == sorted(annotations)
    assert split_cast_note(annotations["eagle-first"]) == (original, [actor])
    assert split_cast_note(annotations["eagle-second"]) == ("Original free text\n", [actor])
    for item_id in ids.values():
        service.edit(item_id, "retry")
    assert worker.run_until_idle(max_jobs=2) == 2
    assert len(updates) == 2

    restored = get_resource_database(tmp_path / "new.sqlite3")
    assert CatalogSyncService(restored).sync(("eagle",))["eagle"]["count"] == 2
    with restored.engine.connect() as conn:
        notes = dict(conn.execute(text("SELECT identity_key,description FROM catalog_items")).tuples().all())
        assert notes["eagle:eagle-first"] == original
        links = conn.execute(text("SELECT DISTINCT person_id FROM item_people")).scalars().all()
        assert links == [actor["id"]]
        assert conn.execute(text("SELECT count(*) FROM item_people")).scalar_one() == 2

    PersonService(database).rename(actor["id"], "新藝名")
    assert worker.run_until_idle(max_jobs=2) == 2
    assert split_cast_note(annotations["eagle-first"])[1] == [{"id": actor["id"], "name": "新藝名"}]
    service.edit(ids["eagle-first"], "remove", person_id=actor["id"])
    assert worker.run_until_idle(max_jobs=1) == 1
    assert annotations["eagle-first"] == original

    # A stale external copy cannot resurrect a removed association in the existing Catalog.
    annotations["eagle-first"] = merge_cast_note(original, [actor])
    sync.sync(("eagle",), full_rescan=True)
    assert not service.details(ids["eagle-first"])["cast"]
    with database.engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM processing_jobs WHERE job_type=:type"),
                            {"type": CAST_JOB}).scalar_one() >= 2


def test_performer_links_use_id_even_with_a_name_alias(cast_library):
    app, database, ids = cast_library
    service = VideoCastService(database)
    service.edit(ids["first"], "create", name="Alex")
    actor = service.details(ids["first"])["cast"][0]
    service.edit(ids["second"], "add", person_id=actor["id"])
    service.edit(ids["different"], "create", name="Alex")
    AliasService(database).save("people", "Alex", "Alex Lee")
    client = app.test_client()
    watch = client.get(f'/watch/{ids["first"]}/?mode=non-h')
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
            page.goto(f'{base}/watch/{ids["first"]}/?mode=non-h', wait_until="domcontentloaded")
            metadata = page.locator('.video-metadata > summary')
            expect(page.get_by_text("尚未確認")).to_be_hidden()
            metadata.click()
            expect(page.get_by_text("尚未確認")).to_be_visible()
            page.get_by_role("link", name="編輯演員").click()
            name = page.get_by_label("新演員名稱")
            name.fill("巡演林")
            name.press("Enter")
            expect(page.get_by_role("link", name="巡演林", exact=True)).to_be_visible()

            page.goto(f'{base}/watch/{ids["second"]}/?mode=non-h', wait_until="domcontentloaded")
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
