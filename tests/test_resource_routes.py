import io
import tempfile
from pathlib import Path
from urllib.parse import unquote_plus

import pytest
from bs4 import BeautifulSoup
from flask import Flask

from routes import register_routes
from src.flowinone.resource_library.database import get_resource_database
from src.flowinone.resource_library.jobs import JobQueue
from src.flowinone.catalog.browse import CatalogService


PROJECT_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def resource_app(tmp_path):
    app = Flask(
        "flowinone-resource-test",
        template_folder=str(PROJECT_ROOT / "templates"),
        static_folder=str(PROJECT_ROOT / "static"),
    )
    app.config.update(
        TESTING=True,
        FLOWINONE_RESOURCE_DB_PATH=str(tmp_path / "resource.db"),
        CHROME_BOOKMARK_PATH=str(tmp_path / "Bookmarks"),
        FLOWINONE_RESOURCE_LINK_THUMBNAILS=False,
    )
    register_routes(app)
    return app


def test_resource_pages_and_json_crud(resource_app):
    client = resource_app.test_client()
    resource_page = client.get("/resources/")
    assert resource_page.status_code == 200
    global_search = BeautifulSoup(resource_page.data, "html.parser").select_one(
        "form.search-container"
    )
    assert global_search is not None
    assert global_search.select_one('input[name="scope"]')["value"] == "all"
    page = BeautifulSoup(resource_page.data, "html.parser")
    assert page.select_one('form[action="/resources/"] input[name="url"]') is not None
    assert page.select_one("#resource-management[open]") is None
    assert page.select_one(".resource-grid") is None


    created = client.post(
        "/api/resources",
        json={"url": "https://example.com/route", "title": "Route Resource", "enqueue": False},
    )
    assert created.status_code == 201
    resource = created.get_json()["resource"]
    assert client.get(resource["detail_url"]).status_code == 200
    assert b"Route Resource" in client.get("/resources/").data
    old_search = client.get("/resources/?q=Route&source_type=web_page")
    assert old_search.status_code == 302
    assert old_search.headers["Location"] == "/navigator/?scope=all&source=resources&q=Route&type=web_page"
    assert b"Route Resource" in client.get(old_search.headers["Location"]).data

    patched = client.patch(
        f"/api/resources/{resource['id']}", json={"title": "Renamed Resource"}
    )
    assert patched.status_code == 200
    assert patched.get_json()["title"] == "Renamed Resource"
    tagged = client.post(
        f"/api/resources/{resource['id']}/tags", json={"tags": ["AI", "Architecture"]}
    )
    assert tagged.status_code == 200
    assert "AI" in tagged.get_json()["tag_names"]
    ai_tag = next(tag for tag in tagged.get_json()["tags"] if tag["name"] == "AI")
    removed = client.delete(f"/api/resources/{resource['id']}/tags/{ai_tag['id']}")
    assert removed.status_code == 200
    assert "AI" not in removed.get_json()["tag_names"]
    assert client.post(f"/api/resources/{resource['id']}/status", json={}).status_code == 404
    assert client.post(f"/api/resources/{resource['id']}/promote", json={}).status_code == 404


def test_selected_resources_queue_bounded_on_demand_enrichment(resource_app):
    client = resource_app.test_client()
    ids = [
        client.post("/api/resources", json={"url": f"https://example.com/pilot-{index}", "enqueue": False}).get_json()["resource"]["id"]
        for index in range(2)
    ]
    page = BeautifulSoup(client.get("/resources/").data, "html.parser")
    form = page.select_one('form[action^="/resources/enrich-selection"]')
    assert form is not None
    assert {field["value"] for field in form.select('input[name="resource_id"]')} == set(ids)
    token = form.select_one('input[name="csrf_token"]')["value"]
    empty = client.post(form["action"], data={"csrf_token": token}, follow_redirects=True)
    assert "請選擇 1–50 筆資源" in empty.get_data(as_text=True)

    response = client.post(
        form["action"], data={"csrf_token": token, "resource_id": ids}, follow_redirects=True
    )
    assert "已排入 2 筆資源的擷取工作" in response.get_data(as_text=True)
    queue = JobQueue(get_resource_database(Path(resource_app.config["FLOWINONE_RESOURCE_DB_PATH"])))
    for resource_id in ids:
        assert {job["job_type"] for job in queue.list_for_resource(resource_id)} == {
            "fetch_metadata", "download_thumbnail", "extract_content"
        }


def test_named_view_is_shareable_and_visible_in_resource_detail(resource_app):
    client = resource_app.test_client()
    created = client.post(
        "/api/resources",
        json={"url": "https://example.com/current-view", "title": "Current view article", "enqueue": False},
    ).get_json()["resource"]
    database = get_resource_database(Path(resource_app.config["FLOWINONE_RESOURCE_DB_PATH"]))
    saved = CatalogService(database).save_search(
        "我的研究視角", {"q": "Current view", "scope": "all", "sources": ["resources"]}
    )
    entry = client.get(f"/navigator/views/{saved['id']}/")
    assert entry.status_code == 302
    assert f"context={saved['id']}" in entry.headers["Location"]
    page = BeautifulSoup(client.get(entry.headers["Location"]).data, "html.parser")
    context = page.select_one(".current-context")
    assert "我的研究視角" in context.get_text()
    assert f"/navigator/views/{saved['id']}/" in page.select_one('.catalog-share-context [data-context-share-url]')["value"]
    navigator_clear = context.find_parent("details", class_="navigator-advanced").find("a", string="清除篩選")["href"]
    assert BeautifulSoup(client.get(navigator_clear).data, "html.parser").select_one(".current-context") is None
    resource_link = page.select_one(".gallery-card-media")["href"]
    assert resource_link.startswith(created["detail_url"] + "?return_to=")

    detail = BeautifulSoup(client.get(resource_link).data, "html.parser")
    detail_context = detail.select_one(".current-context")
    assert "我的研究視角" in detail_context.get_text()
    back_url = detail_context.find("a", string="返回收藏")["href"]
    assert f"context={saved['id']}" in back_url
    assert "我的研究視角" in BeautifulSoup(client.get(back_url).data, "html.parser").select_one(".current-context").get_text()
    clear_url = detail_context.find("a", string="清除條件")["href"]
    assert BeautifulSoup(client.get(clear_url).data, "html.parser").select_one(".current-context") is None

    changed_response = client.get(f"/navigator/?scope=all&source=resources&q=other&context={saved['id']}")
    assert changed_response.status_code == 302
    assert "context=" not in changed_response.headers["Location"]
    changed = BeautifulSoup(
        client.get(changed_response.headers["Location"]).data,
        "html.parser",
    )
    assert "目前條件" in changed.select_one(".current-context").get_text()
    assert changed.select_one('form.navigator-query input[name="context"]') is None
    anonymous = BeautifulSoup(
        client.get("/navigator/?scope=all&source=resources&q=Current").data,
        "html.parser",
    )
    assert "目前條件" in anonymous.select_one(".current-context").get_text()
    assert "目前條件" in BeautifulSoup(
        client.get(anonymous.select_one(".gallery-card-media")["href"]).data,
        "html.parser",
    ).select_one(".current-context").get_text()
    assert BeautifulSoup(
        client.get(created["detail_url"] + "?return_to=https://evil.example/").data,
        "html.parser",
    ).select_one(".current-context") is None


def test_renderer_root_and_removed_workflow_routes(resource_app):
    client = resource_app.test_client()
    assert client.get("/").headers["Location"].endswith("/home/")
    for path in (
        "/build/",
        "/think/",
        "/learn/",
        "/scan/",
        "/recover/",
        "/write/",
        "/entries/",
        "/projects/",
        "/inspiration/",
        "/notes/",
    ):
        assert client.get(path).status_code == 404


def test_chrome_upload_api_imports_json(resource_app):
    payload = b'''{
      "roots": {
        "bookmark_bar": {
          "type": "folder", "name": "Bookmarks", "children": [
            {"type": "url", "id": "1", "name": "Imported", "url": "https://example.com/imported"}
          ]
        }
      }
    }'''
    client = resource_app.test_client()
    response = client.post(
        "/api/imports/chrome",
        data={"format": "json", "file": (io.BytesIO(payload), "bookmarks.json")},
        content_type="multipart/form-data",
    )
    assert response.status_code == 200
    assert response.get_json()["created"] == 1


def test_bookmark_upload_pages_share_import_and_cleanup(resource_app, monkeypatch, tmp_path):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    payload = b'{"roots":{"bookmark_bar":{"type":"folder","children":[{"type":"url","name":"Shared upload","url":"https://example.com/shared-upload"}]}}}'
    client = resource_app.test_client()
    index = BeautifulSoup(client.get("/resources/").data, "html.parser")
    csrf_token = index.select_one('form[action="/resources/import/upload"] input[name="csrf_token"]')["value"]

    page = client.post(
        "/resources/import/upload",
        data={"csrf_token": csrf_token, "enqueue": "0", "file": (io.BytesIO(payload), "bookmarks.json")},
        content_type="multipart/form-data",
    )
    assert page.status_code == 302
    assert "匯入完成：新增 1" in unquote_plus(page.headers["Location"])

    api = client.post(
        "/api/imports/chrome",
        data={"file": (io.BytesIO(payload), "bookmarks.json")},
        content_type="multipart/form-data",
    )
    assert api.status_code == 200
    assert api.get_json()["duplicates"] == 1

    invalid = client.post(
        "/api/imports/chrome",
        data={"file": (io.BytesIO(b"invalid JSON"), "bookmarks.json")},
        content_type="multipart/form-data",
    )
    assert invalid.status_code == 400
    assert list(tmp_path.glob("flowinone-bookmarks-*")) == []


@pytest.mark.parametrize('checked', [False, True])
def test_chrome_import_respects_preview_and_content_checkbox(resource_app, checked):
    import json
    bookmarks = Path(resource_app.config['CHROME_BOOKMARK_PATH'])
    bookmarks.write_text(json.dumps({'roots': {'bookmark_bar': {'type': 'folder', 'children': [
        {'type': 'url', 'name': 'Checkbox import', 'url': 'https://example.com/checkbox-import'}
    ]}}}), encoding='utf-8')
    client = resource_app.test_client()
    page = BeautifulSoup(client.get('/resources/').data, 'html.parser')
    form = page.select_one('form[action="/resources/import/chrome"]')
    data = {'csrf_token': form.select_one('[name="csrf_token"]')['value']}
    if checked:
        data['enqueue'] = '1'
    response = client.post(form['action'], data=data, follow_redirects=True)
    assert response.status_code == 200
    assert '同步完成：新增 1' in response.get_data(as_text=True)
    database = get_resource_database(Path(resource_app.config['FLOWINONE_RESOURCE_DB_PATH']))
    with database.engine.connect() as conn:
        jobs = conn.exec_driver_sql('SELECT job_type FROM processing_jobs').scalars().all()
    assert set(jobs) == ({'fetch_metadata', 'download_thumbnail', 'extract_content'} if checked else set())


@pytest.mark.parametrize('scenario', ['same_second', 'reused_history', 'no_current_hash'])
def test_detail_reads_current_snapshot_even_when_timestamp_order_disagrees(resource_app, tmp_path, scenario):
    from src.flowinone.resource_library.models import Resource, ResourceContent

    client = resource_app.test_client()
    resource = client.post('/api/resources', json={
        'url': 'https://example.com/current-snapshot', 'enqueue': False,
    }).get_json()['resource']
    database = get_resource_database(Path(resource_app.config['FLOWINONE_RESOURCE_DB_PATH']))
    old_path, new_path = tmp_path / 'old.txt', tmp_path / 'new.txt'
    old_path.write_text('Historical snapshot text', encoding='utf-8')
    new_path.write_text('Updated snapshot text', encoding='utf-8')
    expected = 'Historical snapshot text' if scenario == 'reused_history' else 'Updated snapshot text'
    with database.session(write=True) as session:
        session.add_all([
            ResourceContent(id='f' * 32, resource_id=resource['id'], content_type='article_text',
                            content_path=str(old_path), content_hash='old', created_at='2026-10-23T00:00:00+00:00'),
            ResourceContent(id='0' * 32, resource_id=resource['id'], content_type='article_text',
                            content_path=str(new_path), content_hash='new',
                            created_at='2026-10-23T00:00:00+00:00' if scenario == 'same_second' else '2026-10-23T00:00:01+00:00'),
        ])
        session.get(Resource, resource['id']).content_hash = (
            None if scenario == 'no_current_hash' else 'old' if scenario == 'reused_history' else 'new'
        )
    response = client.get(resource['detail_url'])
    assert response.status_code == 200
    page = BeautifulSoup(response.data, 'html.parser')
    assert page.select_one('.resource-reader').get_text() == expected


def test_detail_file_manager_accepts_current_eagle_library_and_rejects_other_paths(resource_app, monkeypatch, tmp_path):
    from src.file_handler import eagle_integration, ExternalServiceError
    from src.flowinone.web import local

    external, internal, eagle, outside = [tmp_path / name for name in ('external', 'internal', 'eagle.library', 'outside')]
    for folder in (external, internal, eagle, outside):
        folder.mkdir()
    for folder in (external, internal, eagle, outside):
        (folder / 'image.jpg').write_bytes(b'image')
    monkeypatch.setattr(local, 'DB_route_external', str(external))
    monkeypatch.setattr(local, 'DB_route_internal', str(internal))
    monkeypatch.setattr(eagle_integration, '_get_eagle_library_path', lambda: str(eagle))
    opened = []
    monkeypatch.setattr(local, '_open_in_file_manager', opened.append)
    client = resource_app.test_client()
    with client.session_transaction() as session:
        session['_flowinone_csrf'] = 'detail-file-manager-test'
    for folder in (external, internal, eagle):
        response = client.post('/open_path/?ui=workbench', data={'csrf_token': 'detail-file-manager-test', 'path': str(folder / 'image.jpg')})
        assert response.status_code == 302
        assert response.location.endswith('ui=workbench')
        assert opened[-1] == str(folder)
    (eagle / 'escape').symlink_to(outside, target_is_directory=True)
    for path in (outside / 'image.jpg', eagle / 'escape' / 'image.jpg'):
        assert client.post('/open_path/', data={'csrf_token': 'detail-file-manager-test', 'path': str(path)}).status_code == 403
    assert len(opened) == 3

    def unavailable():
        raise ExternalServiceError('offline')
    monkeypatch.setattr(eagle_integration, '_get_eagle_library_path', unavailable)
    assert client.post('/open_path/', data={'csrf_token': 'detail-file-manager-test', 'path': str(eagle / 'image.jpg')}).status_code == 403
    assert client.post('/open_path/', data={'csrf_token': 'detail-file-manager-test', 'path': str(external / 'image.jpg')}).status_code == 302


def test_failed_chrome_projection_reports_error_then_allows_same_file_retry(resource_app, monkeypatch):
    import json
    from src.flowinone.catalog.sync import CatalogSyncService

    path = Path(resource_app.config['CHROME_BOOKMARK_PATH'])
    path.write_text(json.dumps({'roots': {'bookmark_bar': {'children': [
        {'type': 'url', 'name': 'Retry', 'url': 'https://example.org/retry'}
    ]}}}), encoding='utf-8')
    client = resource_app.test_client()

    def submit():
        page = BeautifulSoup(client.get('/resources/').data, 'html.parser')
        form = page.select_one('form[action="/resources/import/chrome"]')
        token = form.select_one('[name="csrf_token"]')['value']
        return client.post(form['action'], data={'csrf_token': token}, follow_redirects=True).get_data(as_text=True)

    def fail(*args):
        raise RuntimeError('synthetic failure')

    with monkeypatch.context() as patch:
        patch.setattr(CatalogSyncService, '_sync_resources', fail)
        page = submit()
        assert 'Catalog 同步失敗' in page and '同步完成' not in page
        result = resource_app.test_cli_runner().invoke(args=['resources-sync', '--no-enqueue'])
        assert result.exit_code != 0 and 'Catalog 同步失敗' in result.output
    assert '同步完成' in submit()
    assert 'Chrome 書籤沒有變更' in submit()


def test_resource_search_rebuild_command_after_import(resource_app):
    client = resource_app.test_client()
    created = client.post('/api/resources', json={
        'url': 'https://example.org/rebuild', 'title': 'Reindex', 'enqueue': False,
    }).get_json()['resource']
    db = get_resource_database(Path(resource_app.config['FLOWINONE_RESOURCE_DB_PATH']))
    with db.write_transaction() as conn:
        conn.exec_driver_sql('DELETE FROM resource_fts')
    result = resource_app.test_cli_runner().invoke(args=['resources-rebuild-fts'])
    assert result.exit_code == 0, result.exception
    with db.engine.connect() as conn:
        assert conn.exec_driver_sql('SELECT resource_id, title FROM resource_fts').all() == [(created['id'], 'Reindex')]
