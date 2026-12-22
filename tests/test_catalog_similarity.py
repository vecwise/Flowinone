"""Local duplicate and visual-similarity coverage."""

from __future__ import annotations

import shutil

from PIL import Image
from bs4 import BeautifulSoup

from run import create_app
from src.file_handler import item_db
from src.flowinone.catalog import http as catalog_http
from src.flowinone.catalog.service import CatalogQuery, CatalogService, CatalogSyncService
from src.flowinone.catalog.similarity import CatalogSimilarityService
from src.flowinone.resource_library.database import get_resource_database
from src.flowinone.resource_library.jobs import JobQueue
from src.flowinone.resource_library.worker import ResourceWorker


def _local_catalog(monkeypatch, tmp_path):
    media_root = tmp_path / "media"
    media_root.mkdir()
    original = media_root / "original.png"
    duplicate = media_root / "duplicate.png"
    visually_similar = media_root / "visually-similar.png"
    Image.new("RGB", (32, 24), "red").save(original)
    shutil.copyfile(original, duplicate)
    # This differs at the byte level but its dHash is intentionally equal for
    # a flat field of colour, giving a deterministic perceptual-match fixture.
    Image.new("RGB", (32, 24), "blue").save(visually_similar)

    monkeypatch.setattr(item_db, "ITEM_DB_PATH", str(tmp_path / "items.db"))
    item_db.update_item_database(str(media_root))
    database = get_resource_database(tmp_path / "catalog.db")
    CatalogSyncService(database).sync(("local",))
    items = CatalogService(database).list(
        CatalogQuery.create(scope="gallery", sources=["local"], limit=20)
    )["items"]
    by_title = {item["title"]: item["id"] for item in items}
    return database, by_title


def test_similarity_analysis_identifies_exact_and_visual_matches(monkeypatch, tmp_path):
    database, by_title = _local_catalog(monkeypatch, tmp_path)
    service = CatalogSimilarityService(database)

    first = service.analyze_local_images()
    assert first["candidates"] == 3
    assert first["analyzed"] == 3
    assert first["failed"] == 0
    assert service.analyze_local_images()["skipped"] == 3

    matches = service.similar_images(by_title["original.png"], max_distance=0)
    kinds = {item["title"]: item["match_type"] for item in matches["items"]}
    assert kinds == {
        "duplicate.png": "duplicate",
        "visually-similar.png": "visual",
    }
    status = service.status()
    assert status["analyzed_items"] == 3
    assert status["duplicate_groups"] == 1
    assert status["duplicate_items"] == 2


def test_similarity_job_uses_the_durable_worker_queue(monkeypatch, tmp_path):
    database, by_title = _local_catalog(monkeypatch, tmp_path)
    job = JobQueue(database).queue(
        "catalog_similarity",
        resource_id=None,
        payload={"limit": 20_000, "force": False},
        input_hash="similarity-test",
    )

    assert job["status"] == "pending"
    assert ResourceWorker(database).run_until_idle() == 1
    assert JobQueue(database).get(job["id"])["status"] == "complete"
    matches = CatalogSimilarityService(database).similar_images(
        by_title["original.png"], max_distance=0
    )
    assert matches["analyzed"] is True
    assert matches["items"][0]["match_type"] == "duplicate"


def test_similarity_api_decorates_results_with_safe_launch_targets(monkeypatch, tmp_path, automatic_local):
    database, by_title = _local_catalog(monkeypatch, tmp_path)
    CatalogSimilarityService(database).analyze_local_images()
    app = create_app(
        {
            "TESTING": True,
            "FLOWINONE_RESOURCE_DB_PATH": str(database.path),
            "CHROME_BOOKMARK_PATH": str(tmp_path / "Bookmarks"),
            "FLOWINONE_RESOURCE_LINK_THUMBNAILS": False,
        }
    )

    response = app.test_client().get(
        f'/api/catalog/items/{by_title["original.png"]}/similar-images?max_distance=0'
    )

    assert response.status_code == 200
    payload = response.get_json()
    assert payload["analyzed"] is True
    duplicate = next(item for item in payload["items"] if item["match_type"] == "duplicate")
    assert duplicate["launch_source"] == "local"
    assert duplicate["launch_uri"].startswith("/image/")

    client = app.test_client()
    client.set_cookie('flowinone_browse_mode', 'nsfw')
    response = client.get(f'/api/catalog/items/{by_title["original.png"]}/similar-images', query_string={
        'channel': 'general', 'mode': 'general', 'source': 'local', 'max_distance': 0,
        'return_to': '/navigator/?channel=general',
    })
    assert response.status_code == 200
    assert 'return_to=%2Fnavigator%2F%3Fchannel%3Dgeneral' in response.json['items'][0]['launch_uri']


def test_duplicate_review_groups_exact_hashes_and_persists_a_review_only_canonical(
    monkeypatch, tmp_path
):
    database, by_title = _local_catalog(monkeypatch, tmp_path)
    service = CatalogSimilarityService(database)
    service.analyze_local_images()
    original_path = tmp_path / "media" / "original.png"
    duplicate_path = tmp_path / "media" / "duplicate.png"
    before = {path: path.read_bytes() for path in (original_path, duplicate_path)}

    review = service.duplicate_review()

    assert review["analyzed_items"] == 3
    assert review["duplicate_groups"] == 1
    assert review["duplicate_items"] == 2
    group = review["groups"][0]
    assert {item["id"] for item in group["items"]} == {
        by_title["original.png"],
        by_title["duplicate.png"],
    }
    assert all(item["open_uri"].startswith("/image/") for item in group["items"])
    assert {item["local_path"] for item in group["items"]} == {
        str(original_path),
        str(duplicate_path),
    }

    selected = service.choose_duplicate_canonical(
        group["content_hash"], by_title["original.png"]
    )
    refreshed = service.duplicate_review()["groups"][0]

    assert selected["canonical_item_id"] == by_title["original.png"]
    assert refreshed["canonical_item_id"] == by_title["original.png"]
    assert refreshed["items"][0]["id"] == by_title["original.png"]
    assert {path: path.read_bytes() for path in before} == before


def test_duplicate_review_page_and_safe_actions_use_current_local_duplicate_items(
    monkeypatch, tmp_path
):
    database, by_title = _local_catalog(monkeypatch, tmp_path)
    CatalogSimilarityService(database).analyze_local_images()
    revealed = []
    monkeypatch.setattr(
        catalog_http,
        "_reveal_duplicate_path",
        lambda path: revealed.append(path),
    )
    app = create_app(
        {
            "TESTING": True,
            "FLOWINONE_RESOURCE_DB_PATH": str(database.path),
            "CHROME_BOOKMARK_PATH": str(tmp_path / "Bookmarks"),
            "FLOWINONE_MEDIA_ROOTS": [str(tmp_path / "media")],
            "FLOWINONE_RESOURCE_LINK_THUMBNAILS": False,
        }
    )
    client = app.test_client()

    api_review = client.get("/api/catalog/duplicate-review")
    assert api_review.status_code == 200
    group = api_review.get_json()["groups"][0]
    assert group["canonical_item_id"] in {
        by_title["original.png"],
        by_title["duplicate.png"],
    }

    page = client.get("/catalog/duplicate-review/")
    assert page.status_code == 200
    parsed = BeautifulSoup(page.data, "html.parser")
    assert parsed.select_one("[data-duplicate-review]")
    assert parsed.select_one("[data-duplicate-canonical]")
    assert parsed.select_one("[data-duplicate-reveal]")
    assert parsed.select_one("[data-duplicate-copy-path]")
    assert parsed.select_one('a[href^="/image/"][target="_blank"]')
    assert not parsed.select("[data-delete], [data-duplicate-delete]")

    chosen = client.post(
        "/api/catalog/duplicate-review/canonical",
        json={
            "content_hash": group["content_hash"],
            "canonical_item_id": by_title["original.png"],
        },
    )
    assert chosen.status_code == 200
    assert chosen.get_json()["canonical_item_id"] == by_title["original.png"]

    reveal = client.post(
        f'/api/catalog/duplicate-review/items/{by_title["original.png"]}/reveal'
    )
    assert reveal.status_code == 200
    assert reveal.get_json() == {
        "item_id": by_title["original.png"],
        "revealed": True,
    }
    assert revealed == [tmp_path / "media" / "original.png"]

    navigator = client.get("/navigator/?scope=gallery&mode=nsfw")
    navigator_html = BeautifulSoup(navigator.data, "html.parser")
    assert navigator_html.select_one("[data-catalog-similar-dialog]")
    assert navigator_html.select_one('[data-catalog-similar-item]')


def test_visual_index_and_search(monkeypatch, tmp_path, automatic_local):
    import numpy as np
    from src.flowinone.catalog import visual_index

    db, ids = _local_catalog(monkeypatch, tmp_path)
    def encode(images):
        return np.eye(512, dtype='<f4')[[int(i.getpixel((0, 0))[0] == 0) for i in images]]

    def refresh():
        return visual_index.refresh(db, 'local', encode, lambda *_: None)

    assert refresh()['indexed'] == 3
    assert refresh()['skipped'] == 3
    app = create_app({'TESTING': True, 'FLOWINONE_RESOURCE_DB_PATH': str(db.path),
                      'FLOWINONE_RESOURCE_LINK_THUMBNAILS': False})
    client = app.test_client()
    url = f'/api/catalog/items/{ids["original.png"]}/explore?mode=general&source=local&kind='
    result = client.get(url + 'visual')
    assert result.status_code == 200, result.data
    assert [row['title'] for row in result.json['items']] == ['duplicate.png', 'visually-similar.png']
    copies = client.get(url + 'copies').json['items']
    assert copies[0]['title'] == 'duplicate.png'
    assert [r['recommendation_reason'] for r in copies] == ['完全相同檔案', '近似圖片 · 相差 0 位元']
    CatalogService(db).record_event(ids['duplicate.png'], 'hide')
    assert [r['title'] for r in client.get(url + 'visual').json['items']] == ['visually-similar.png']
    Image.new('RGB', (30, 40), 'green').save(tmp_path / 'media' / 'original.png')
    assert refresh()['indexed'] == 1


def _check_explore(page, width, base, item):
    from playwright.sync_api import expect
    page.set_viewport_size({'width': width, 'height': 900})
    page.goto(base + '/navigator/?scope=gallery&mode=general&source=local')
    card = page.locator(f'[data-navigator-item="{item}"]').first
    card.hover()
    card.locator('.gallery-card-more summary').click()
    expect(card.get_by_text('找相似作品')).to_be_visible()
    expect(card.get_by_text('找相似長相')).to_have_count(0)
    card.get_by_text('找相似圖片').click()
    dialog = page.locator('.explore-dialog')
    expect(dialog.locator('.explore-grid a')).to_have_count(2)
    dialog.get_by_text('重複與近似').click()
    expect(dialog.locator('.explore-grid a').first).to_contain_text('duplicate.png')
    dialog.get_by_text('以此圖搜尋').first.click()
    expect(dialog.locator('.explore-bar')).to_contain_text('duplicate.png')
    result = dialog.locator('.explore-grid a').first
    assert result.get_attribute('href').startswith(base + '/view/')
    result.click()
    expect(page.locator('[data-image-viewer]')).to_be_visible()
    page.go_back()
    expect(dialog.locator('.explore-bar')).to_contain_text('duplicate.png')
    expect(dialog.get_by_text('重複與近似')).to_have_attribute('aria-pressed', 'true')
    dialog.get_by_text('← 返回').click()
    expect(dialog.locator('.explore-bar')).to_contain_text('original.png')
    page.keyboard.press('Escape')
    expect(page.locator('dialog[open]')).to_have_count(0)


def test_visual_explore_desktop(monkeypatch, tmp_path, automatic_local):
    monkeypatch.setattr("src.file_handler.fs_media.DB_route_external", str(tmp_path / "media"))
    from threading import Thread
    import numpy as np
    from playwright.sync_api import sync_playwright
    from werkzeug.serving import make_server
    from src.flowinone.catalog import visual_index

    db, ids = _local_catalog(monkeypatch, tmp_path)
    app = create_app({'TESTING': True, 'FLOWINONE_RESOURCE_DB_PATH': str(db.path),
                      'FLOWINONE_RESOURCE_LINK_THUMBNAILS': False})
    CatalogSimilarityService(db).analyze_local_images()
    url = f'/api/catalog/items/{ids["original.png"]}/explore?mode=general&source=local&kind=copies'
    assert len(app.test_client().get(url).json['items']) == 2
    monkeypatch.setattr(visual_index, 'encoder', lambda: lambda images: np.eye(len(images), 512))
    result = app.test_cli_runner().invoke(args=['catalog-refresh-visual-index', '--source', 'local'])
    assert result.exit_code == 0, result.output
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel='chrome')
            page = browser.new_page()
            page.set_default_timeout(5000)
            for width in (1280, 1440):
                _check_explore(page, width, f'http://127.0.0.1:{server.server_port}', ids['original.png'])
            browser.close()
    finally:
        server.shutdown()
        thread.join()


def test_explore_analyzes_only_requested_item(monkeypatch, tmp_path, automatic_local):
    import numpy as np
    from src.flowinone.catalog import visual_index
    db, ids = _local_catalog(monkeypatch, tmp_path)
    app = create_app({'TESTING': True, 'FLOWINONE_RESOURCE_DB_PATH': str(db.path),
                      'FLOWINONE_RESOURCE_LINK_THUMBNAILS': False})
    client = app.test_client()
    monkeypatch.setattr(visual_index, 'encoder', lambda: lambda images: np.eye(len(images), 512))
    base = f'/api/catalog/items/{ids["original.png"]}/explore'
    params = '?mode=general&source=local&kind=visual'
    assert not client.get(base + params).json['analyzed']
    assert client.post(base + '-analysis' + params.replace('local', 'eagle'), json={}).status_code == 404
    response = client.post(base + '-analysis' + params, json={})
    assert response.status_code == 202
    assert ResourceWorker(db).run_until_idle() == 1
    assert client.get(base + '-analysis?job=' + response.json['job']).json['status'] == 'complete'
    assert client.get(base + params).json['analyzed']
    assert not client.get(base.replace(ids['original.png'], ids['duplicate.png']) + params).json['analyzed']
