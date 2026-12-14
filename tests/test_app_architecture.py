from __future__ import annotations

import io
import logging
import os
import subprocess
import sys
import threading
from pathlib import Path

import config
from run import create_app
from src.flowinone import config as app_config
from src.flowinone.workers import WorkerRuntime


def _test_config(tmp_path):
    return {
        "TESTING": True,
        "FLOWINONE_RESOURCE_DB_PATH": str(tmp_path / "flowinone.db"),
        "CHROME_BOOKMARK_PATH": str(tmp_path / "Bookmarks"),
        "FLOWINONE_RESOURCE_LINK_THUMBNAILS": False,
    }


def test_root_entry_points_keep_shared_config_and_assets(tmp_path):
    root = Path(__file__).resolve().parents[1]
    assert config is app_config
    assert config.CONFIG_JSON_PATH == root / "config.json"
    app = create_app(_test_config(tmp_path))
    assert Path(app.root_path) == root
    assert app.test_client().get("/static/css/main_styles.css").status_code == 200


def test_readiness_checks_current_database_without_loading_inventory(tmp_path, monkeypatch):
    from src.flowinone.catalog.inventory import InventoryService
    from src.flowinone.resource_library.database import upgrade_database

    def unexpected_query(*_args):
        raise AssertionError("readiness loaded the inventory")

    monkeypatch.setattr(InventoryService, "overview", unexpected_query)
    settings = {**_test_config(tmp_path), "FLOWINONE_AUTO_MIGRATE": False}
    path = Path(settings["FLOWINONE_RESOURCE_DB_PATH"])
    client = create_app(settings).test_client()
    assert client.get("/readyz").status_code == 503
    assert not path.exists()

    upgrade_database(path)
    assert client.get("/readyz").status_code == 200


def test_current_database_skips_alembic_upgrade(tmp_path, monkeypatch):
    from alembic import command

    from src.flowinone.resource_library.database import ensure_database_current, upgrade_database

    path = tmp_path / "current.sqlite3"
    upgrade_database(path)

    def unexpected_upgrade(*_args):
        raise AssertionError("current database entered the Alembic upgrade environment")

    monkeypatch.setattr(command, "upgrade", unexpected_upgrade)
    upgrade_database(path)
    ensure_database_current(path)


def test_idle_resource_worker_defers_extractors_and_pdf_renderer(tmp_path):
    script = """
import sys
from src.flowinone.resource_library.worker import ResourceWorker

worker = ResourceWorker()
assert 'src.flowinone.resource_library.enrichment' not in sys.modules
assert 'src.flowinone.resource_library.extractors' not in sys.modules
assert 'fitz' not in sys.modules and 'pymupdf' not in sys.modules

assert worker.enrichment.database is worker.database
assert worker.enrichment is worker.enrichment
assert 'src.flowinone.resource_library.extractors' in sys.modules
assert 'fitz' not in sys.modules and 'pymupdf' not in sys.modules
"""
    result = subprocess.run(
        [sys.executable, "-c", script],
        env={**os.environ, "FLOWINONE_DATA_DIR": str(tmp_path),
             "FLOWINONE_RESOURCE_DB_PATH": str(tmp_path / "worker.sqlite3")},
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stderr


def test_application_factory_registers_source_blueprints_without_workers(tmp_path):
    before = {thread.name for thread in threading.enumerate()}
    app = create_app(_test_config(tmp_path))
    after = {thread.name for thread in threading.enumerate()}

    endpoints = {rule.endpoint: rule.rule for rule in app.url_map.iter_rules()}
    assert endpoints["local.view_item_db"] == "/item_db"
    assert endpoints["chrome.view_chrome_folder"] == "/chrome/<path:folder_path>/"
    assert endpoints["eagle.view_eagle_image"] == "/EAGLE_image/<item_id>/"
    assert endpoints["media.view_image"] == "/image/<path:image_path>"
    assert endpoints["catalog.navigator_page"] == "/navigator/"
    assert endpoints["catalog.api_items"] == "/api/catalog/items"
    assert endpoints["catalog.api_person_create"] == "/api/people"
    assert endpoints["resource_library.resource_index"] == "/resources/"
    assert endpoints["resource_library.api_resources_create"] == "/api/resources"
    assert {
        "catalog-sync", "catalog-ocr", "catalog-similarity-rebuild",
        "resources-sync", "resources-worker", "resources-db-upgrade",
    } <= set(app.cli.commands)
    assert not {name for name in after - before if name.startswith("flowinone-")}


def test_api_contract_rejects_coercion_unknown_fields_and_bad_query(tmp_path):
    client = create_app(_test_config(tmp_path)).test_client()

    coerced = client.post(
        "/api/resources",
        json={"url": "https://example.com", "enqueue": "false"},
    )
    assert coerced.status_code == 400
    assert coerced.get_json()["error"] == "invalid_request"
    assert coerced.get_json()["details"][0]["field"] == "enqueue"

    unknown = client.post(
        "/api/catalog/sync",
        json={"sources": ["local"], "surprise": True},
    )
    assert unknown.status_code == 400
    assert unknown.get_json()["details"][0]["field"] == "surprise"

    invalid_query = client.get("/api/resources?per_page=1000")
    assert invalid_query.status_code == 400
    assert invalid_query.is_json
    assert invalid_query.get_json()["details"][0]["field"] == "per_page"

    malformed = client.post(
        "/api/catalog/sync", data="{", content_type="application/json"
    )
    assert malformed.status_code == 400
    assert malformed.get_json()["details"][0]["type"] == "json_invalid"


def test_api_http_errors_use_the_error_contract(tmp_path):
    response = create_app(_test_config(tmp_path)).test_client().get("/api/not-found")
    assert response.status_code == 404
    assert response.get_json() == {
        "error": "The requested URL was not found on the server. If you entered the URL manually please check your spelling and try again.",
        "details": [],
    }


def test_json_api_success_responses_satisfy_declared_contracts(tmp_path):
    client = create_app(_test_config(tmp_path)).test_client()

    created = client.post(
        "/api/resources",
        json={
            "url": "https://example.com/schema-contract",
            "title": "Schema contract",
            "enqueue": False,
        },
    )
    assert created.status_code == 201
    resource_id = created.get_json()["resource"]["id"]

    assert client.get("/api/resources").status_code == 200
    assert client.get(f"/api/resources/{resource_id}").status_code == 200
    assert client.get(f"/api/resources/{resource_id}/similar").status_code == 200
    assert client.post(
        f"/api/resources/{resource_id}/enrich",
        json={"include_ai": False, "force": False},
    ).status_code == 202

    catalog = client.get("/api/catalog/items?source=resources")
    assert catalog.status_code == 200
    item_id = catalog.get_json()["items"][0]["id"]
    assert client.get(f"/api/catalog/items/{item_id}").status_code == 200
    assert client.post(
        f"/api/catalog/items/{item_id}/events", json={"event_type": "view"}
    ).status_code == 200
    assert client.get(f"/api/catalog/items/{item_id}/related").status_code == 200
    assert client.get(f"/api/catalog/items/{item_id}/similar-images").status_code == 200
    assert client.get("/api/catalog/facets").status_code == 200
    assert client.get("/api/catalog/sync/status").status_code == 200
    assert client.get("/api/catalog/similarity/status").status_code == 200
    assert client.post(
        "/api/catalog/similarity/rebuild", json={"force": False}
    ).status_code == 202

    session = client.post(
        "/api/catalog/sessions",
        json={"query": {"scope": "all", "sources": ["resources"]}},
    )
    assert session.status_code == 201
    assert client.patch(
        f"/api/catalog/sessions/{session.get_json()['id']}",
        json={
            "query": {"scope": "all", "sources": ["resources"]},
            "scroll_position": 120,
        },
    ).status_code == 200
    assert client.get("/api/catalog/sessions").status_code == 200

    person = client.post("/api/people", json={"display_name": "Designer"})
    assert person.status_code == 201
    assert client.patch(
        f"/api/people/{person.get_json()['id']}",
        json={"display_name": "Researcher"},
    ).status_code == 200

    assert client.get("/api/bookmark-thumbnails/status").status_code == 200
    assert client.post(
        "/api/bookmark-thumbnails/enqueue", json={"ids": [], "force": False}
    ).status_code == 200


class _FakeWorker:
    def __init__(self):
        self.started = threading.Event()
        self.stopped = threading.Event()

    def run_forever(self):
        self.started.set()
        self.stopped.wait(timeout=2)

    def stop(self):
        self.stopped.set()


def test_dedicated_worker_runtime_owns_and_stops_both_workers():
    thumbnail = _FakeWorker()
    resource = _FakeWorker()
    runtime = WorkerRuntime(
        thumbnail_worker=thumbnail,  # type: ignore[arg-type]
        resource_worker=resource,  # type: ignore[arg-type]
    )
    thread = threading.Thread(target=runtime.run_forever)
    thread.start()
    assert thumbnail.started.wait(timeout=1)
    assert resource.started.wait(timeout=1)

    runtime.stop()
    thread.join(timeout=2)
    assert not thread.is_alive()
    assert thumbnail.stopped.is_set()
    assert resource.stopped.is_set()


def test_dedicated_worker_runtime_owns_and_stops_source_watcher():
    thumbnail = _FakeWorker()
    resource = _FakeWorker()
    watcher = _FakeWorker()
    runtime = WorkerRuntime(
        thumbnail_worker=thumbnail,  # type: ignore[arg-type]
        resource_worker=resource,  # type: ignore[arg-type]
        source_watcher=watcher,  # type: ignore[arg-type]
    )
    thread = threading.Thread(target=runtime.run_forever)
    thread.start()
    assert watcher.started.wait(timeout=1)

    runtime.stop()
    thread.join(timeout=2)
    assert not thread.is_alive()
    assert watcher.stopped.is_set()


def test_database_migration_preserves_worker_failure_logs(tmp_path, monkeypatch):
    from src.flowinone.resource_library.database import upgrade_database
    from src.flowinone.workers import LOGGER

    monkeypatch.setattr(LOGGER, "disabled", False)
    upgrade_database(tmp_path / "worker-logging.db")

    output = io.StringIO()
    handler = logging.StreamHandler(output)
    LOGGER.addHandler(handler)
    try:
        def inaccessible_data():
            raise PermissionError("data directory is inaccessible")

        WorkerRuntime._run("thumbnail worker", inaccessible_data)
    finally:
        LOGGER.removeHandler(handler)
        handler.close()

    assert "thumbnail worker stopped unexpectedly" in output.getvalue()
    assert "PermissionError: data directory is inaccessible" in output.getvalue()


def test_shared_path_settings_and_annotations(tmp_path, monkeypatch):
    from typing import get_type_hints
    from src.flowinone import paths
    from src.flowinone.resource_library.settings import ResourceSettings

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv('FLOWINONE_DATA_DIR', '  storage  ')
    monkeypatch.setenv('FLOWINONE_RESOURCE_DB_PATH', '  ')
    monkeypatch.setenv('FLOWINONE_RESOURCE_CONTENT_DIR', '  ./content  ')
    settings = ResourceSettings.from_environment()
    assert settings.data_dir == paths.data_dir() == tmp_path / 'storage'
    assert settings.database_path == settings.data_dir / 'flowinone.sqlite3'
    assert settings.content_dir == tmp_path / 'content'
    assert get_type_hints(ResourceSettings)['llm_model'] == str | None
