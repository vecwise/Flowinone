"""Offline first-run and restart journeys with an independent Windows-style library."""
import hashlib
import subprocess
import sys
from pathlib import Path
from threading import Thread
from time import monotonic, sleep

import pytest
from werkzeug.serving import make_server

from src.eagle_api.models import EaglePage
from src.file_handler.models import ExternalServiceError
from src.flowinone.app import create_app
from src.flowinone.catalog import eagle_library, eagle_sync
from src.flowinone.catalog.browse import CatalogService
from src.flowinone.catalog.query import CatalogQuery
from src.flowinone.catalog.sync import CatalogSyncService
from src.flowinone.catalog.watch import CatalogSourceWatcher
from src.flowinone.resource_library.database import get_resource_database
from src.flowinone.resource_library.worker import ResourceWorker


def install_source(monkeypatch):
    source = dict(identity="A", name="Studio", path="D:/Studio.library", version="1")
    rows = [dict(id="a", name="Photo", media_type="image", ext="jpg", folders=["art"]),
            dict(id="b", name="Clip", media_type="video", ext="mp4", folders=["art"])]

    def current(**kwargs):
        if source.get("offline"):
            raise ExternalServiceError("offline")
        return dict(source)

    def page(offset=0, limit=500):
        return EaglePage(items=rows[offset:offset+limit], total=len(rows), offset=offset, limit=limit)

    def folders(*, detailed=False):
        folder = dict(name="Art", parent_id=None, description="")
        return hashlib.sha256(b"A").hexdigest(), {"art": folder if detailed else "Art"}

    for module in (eagle_library, eagle_sync):
        monkeypatch.setattr(module, "get_eagle_catalog_source", current)
        monkeypatch.setattr(module, "get_eagle_catalog_page", page)
    for module in ("eagle_sync", "eagle_library", "targets", "folders"):
        monkeypatch.setattr("src.flowinone.catalog." + module + ".get_eagle_catalog_folders", folders)
    return source


@pytest.fixture
def fresh(tmp_path, monkeypatch):
    source = install_source(monkeypatch)
    monkeypatch.setattr("src.flowinone.catalog.blueprint.is_eagle_available", lambda: True)
    monkeypatch.setattr("src.flowinone.web.common.is_eagle_available", lambda: True)
    monkeypatch.setattr("src.flowinone.web.common.has_chrome_bookmarks", lambda: False)
    monkeypatch.setattr("src.flowinone.web.common.has_db_main", lambda: False)
    path = tmp_path / "startup.db"
    app = create_app({"TESTING": True, "FLOWINONE_RESOURCE_DB_PATH": str(path),
                      "FLOWINONE_CATALOG_SYNC_INLINE": False})
    db = get_resource_database(path)
    with db.write_transaction() as conn:
        CatalogSyncService(db)._upsert(
            conn, identity_key="bookmarks:guide", source_kind="bookmarks", source_key="guide",
            item_type="web_page", title="Studio Guide", detail_uri="https://example.test/guide",
        )
    return app, db, source, ResourceWorker(db)


def run_job(worker):
    jobs = worker._claim(1)
    assert len(jobs) == 1 and jobs[0]["payload"]["sources"] == ["eagle"]
    worker._process(jobs[0])


def test_pin_and_restart(fresh):
    app, db, source, worker = fresh
    client = app.test_client()
    assert client.post("/api/catalog/eagle/primary", json={"identity": "B"}).status_code == 409
    assert not worker.queue.list_active("catalog_sync")
    assert client.post("/api/catalog/eagle/primary", json={"identity": "A"}).status_code == 200
    assert len(worker.queue.list_active("catalog_sync")) == 1
    service = eagle_library.EagleLibraryService(db)
    service.check_startup()
    run_job(worker)
    assert CatalogService(db).sync_status()["eagle"]["status"] == "complete"
    service.check_startup()
    assert not worker.queue.list_active("catalog_sync")
    watcher = CatalogSourceWatcher(db, signatures={"eagle": lambda: source["version"]},
                                   debounce_seconds=0)
    watcher.set_enabled(True)
    watcher.process_once()
    source.update(version="2", offline=True)
    assert not service.check_startup()
    source.update(offline=False, identity="B")
    assert not service.check_startup()
    assert not worker.queue.list_active("catalog_sync")
    source.update(identity="A")
    assert service.check_startup()
    watcher.process_once()
    assert len(worker.queue.list_active("catalog_sync")) == 1
    run_job(worker)
    state = CatalogService(db).sync_status()["eagle"]
    assert state["status"] == "complete" and not state["full_rescan"] and state["skipped"] == 2
    assert not worker.queue.list_active("catalog_sync")


def interrupted_worker(path):
    """Stop between pages while a real worker holds the lease."""
    with pytest.MonkeyPatch.context() as patch:
        install_source(patch)
        page = eagle_sync.get_eagle_catalog_page

        def wait_on_second_page(offset=0, limit=1):
            if offset:
                path.with_suffix(".waiting").touch()
                sleep(60)
            return page(offset, limit)

        patch.setattr(eagle_sync, "EAGLE_SYNC_PAGE_SIZE", 1)
        patch.setattr(eagle_sync, "get_eagle_catalog_page", wait_on_second_page)
        run_job(ResourceWorker(get_resource_database(path, migrate=False)))


def test_restart_during_sync(fresh, monkeypatch):
    app, db, source, worker = fresh
    library = eagle_library.EagleLibraryService(db)
    library.pin("A")
    assert library.check_startup()
    command = [
        sys.executable, "-c",
        "import sys; from pathlib import Path; sys.path.insert(0, 'tests'); "
        "from test_eagle_startup import interrupted_worker; interrupted_worker(Path(sys.argv[1]))",
        str(db.path),
    ]
    with subprocess.Popen(command, cwd=Path(__file__).resolve().parents[1]) as process:
        try:
            deadline = monotonic() + 30
            while not db.path.with_suffix(".waiting").exists():
                assert process.poll() is None and monotonic() < deadline
                sleep(0.05)
            state = app.test_client().get("/api/catalog/sync/status").json["sources"]["eagle"]
            assert (state["processed"], state["total"]) == (1, 2)
        finally:
            process.kill()
    # Advance only the fixture's lease, without waiting three minutes.
    with db.write_transaction() as conn:
        conn.exec_driver_sql("UPDATE processing_jobs SET lease_expires_at='2000-01-01' WHERE status='running'")
    monkeypatch.setattr(eagle_sync, "EAGLE_SYNC_PAGE_SIZE", 1)
    assert library.check_startup()
    assert len(worker.queue.list_active("catalog_sync")) == 1
    run_job(worker)
    result = CatalogService(db).sync_status()["eagle"]
    assert result["status"] == "complete" and result["resumed"]


@pytest.mark.parametrize("width", [1280, 1440])
def test_desktop_eagle_first_run(fresh, width):
    from playwright.sync_api import sync_playwright, expect
    app, db, source, worker = fresh
    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel="chrome", headless=True)
            page = browser.new_page(viewport={"width": width, "height": 900})
            page.goto(f"http://127.0.0.1:{server.server_port}/")
            panel = page.locator("#eagle-startup")
            expect(panel).to_contain_text("Studio")
            expect(panel).to_contain_text("2 筆")
            assert [row["title"] for row in CatalogService(db).list(CatalogQuery.create())["items"]] == ["Studio Guide"]
            page.get_by_role("button", name="稍後設定").click()
            expect(panel).to_be_hidden()
            assert eagle_library.EagleLibraryService(db).primary() is None
            assert not worker.queue.list_active("catalog_sync")
            page = browser.new_page(viewport={"width": width, "height": 900})
            page.goto(f"http://127.0.0.1:{server.server_port}/")
            panel = page.locator("#eagle-startup")
            page.get_by_role("button", name="設為主要庫並開始同步").click()
            expect(panel).to_contain_text("排隊")
            run_job(worker)
            expect(panel).to_contain_text("同步完成", timeout=10000)
            panel.get_by_role("link", name="瀏覽 Eagle").click()
            expect(page.locator("main")).to_contain_text("Art")
            assert not worker.queue.list_active("catalog_sync")
            signature = hashlib.sha256(b"A").hexdigest()
            result = CatalogService(db).list(CatalogQuery.create(
                sources=["eagle"], mode="nsfw", channel="album", album_reading=True,
                target=f"eagle_folder:{signature}:art"))
            assert {"Photo", "Clip"} <= {row["title"] for row in result["items"]}
            browser.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
