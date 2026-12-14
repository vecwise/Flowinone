"""Source management reconnects to durable synchronization jobs."""
from pathlib import Path

import pytest

from run import create_app
from src.flowinone.resource_library.database import get_resource_database
from src.flowinone.resource_library.jobs import JobQueue


def test_sync_status_exposes_only_active_catalog_jobs(tmp_path):
    app = create_app({'TESTING': True, 'FLOWINONE_RESOURCE_DB_PATH': str(tmp_path / 'sources.db'),
                      'FLOWINONE_CATALOG_SYNC_INLINE': False})
    client = app.test_client()
    job = client.post('/api/catalog/sync', json={'sources': ['resources']}).get_json()['job']
    db = get_resource_database(Path(app.config['FLOWINONE_RESOURCE_DB_PATH']))
    queue = JobQueue(db)
    queue.queue('catalog_similarity', resource_id=None)
    active = client.get('/api/catalog/sync/status').get_json()['active_jobs']
    assert [row['id'] for row in active] == [job['id']]
    assert active[0]['status'] == 'pending'
    assert active[0]['payload']['sources'] == ['resources']
    queue.claim('source-management-test', limit=1)
    assert client.get('/api/catalog/sync/status').get_json()['active_jobs'][0]['status'] == 'running'
    queue.fail(job['id'], 'Temporary failure', owner='source-management-test')
    assert client.get('/api/catalog/sync/status').get_json()['active_jobs'][0]['status'] == 'retry'
    with db.write_transaction() as conn:
        conn.exec_driver_sql("UPDATE processing_jobs SET run_after='2000-01-01' WHERE id=?", (job['id'],))
    queue.claim('retry')
    queue.complete(job['id'], owner='retry')
    assert client.get('/api/catalog/sync/status').get_json()['active_jobs'] == []


@pytest.mark.parametrize('ui,width', [('baseline', 1280), ('baseline', 1440), ('workbench', 1280), ('workbench', 1440)])
def test_management_reload_tracks_existing_job(tmp_path, monkeypatch, ui, width):
    from threading import Thread
    from sqlalchemy import text
    from werkzeug.serving import make_server
    playwright = pytest.importorskip('playwright.sync_api')
    monkeypatch.setattr('src.flowinone.web.common.compute_feature_flags', lambda: {'db': True, 'chrome': False, 'eagle': False})
    monkeypatch.setattr('src.flowinone.catalog.eagle_library.EagleLibraryService.status',
                        lambda self: {'primary': None, 'current': None, 'state': 'unavailable', 'allowed': False})
    app = create_app({'TESTING': True, 'FLOWINONE_RESOURCE_DB_PATH': str(tmp_path / 'reload.db'),
                      'FLOWINONE_CATALOG_SYNC_INLINE': False})
    db = get_resource_database(Path(app.config['FLOWINONE_RESOURCE_DB_PATH']))
    queue = JobQueue(db)
    job = queue.queue('catalog_sync', resource_id=None, payload={'sources': ['resources']})
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with playwright.sync_playwright() as p:
            try:
                browser = p.chromium.launch(channel='chrome', headless=True)
            except playwright.Error as exc:
                pytest.skip(f'Chrome required for desktop checks: {exc}')
            page = browser.new_page(viewport={'width': width, 'height': 900})
            posts = []
            page.on('request', lambda request: posts.append(request.url) if request.method == 'POST' else None)
            page.goto(f'http://127.0.0.1:{server.server_port}/library/sources/?ui={ui}', wait_until='networkidle')
            page.wait_for_function('document.querySelector("#catalog-reindex").disabled')
            assert page.locator('[data-catalog-sync-source="resources"]').get_attribute('data-status') == 'queued'
            page.reload(wait_until='networkidle')
            page.wait_for_function('document.querySelector("#catalog-incremental-sync").disabled')
            with db.write_transaction() as conn:
                conn.execute(text("INSERT INTO catalog_sync_state(source_kind,status,item_count,synced_at) VALUES('resources','complete',7,'2026-10-22T00:00:00Z')"))
            queue.claim('reload')
            queue.complete(job['id'], owner='reload')
            page.wait_for_function('!document.querySelector("#catalog-incremental-sync").disabled')
            page.wait_for_timeout(1000)  # Completion also refreshes the source cards.
            assert page.locator('[data-catalog-sync-source="resources"] [data-catalog-sync-detail]').inner_text() == '7 筆'
            assert not posts
            with db.engine.connect() as conn:
                assert conn.exec_driver_sql("SELECT COUNT(*) FROM processing_jobs WHERE job_type='catalog_sync'").scalar() == 1
            browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=3)
