import os
from pathlib import Path
from urllib.parse import quote

from bs4 import BeautifulSoup
from PIL import Image
import pytest

from run import create_app
from src.file_handler import eagle_integration, fs_media, item_db
from src.file_handler.paths import _build_file_route, _build_thumbnail_route
from src.flowinone import config
from src.flowinone.catalog.browse import CatalogService
from src.flowinone.catalog.sync import CatalogSyncService
from src.flowinone.resource_library.database import get_resource_database


def _photo(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    image = Image.effect_noise((1000, 800), 80)
    image.save(path)
    thumb = path.with_name(path.stem + "_thumbnail.png")
    image.resize((120, 96)).save(thumb)
    return thumb


@pytest.fixture
def covers(tmp_path, monkeypatch):
    local = tmp_path / "Local"
    eagle = tmp_path / "Eagle.library"
    local_image = local / "Board" / "Local #100%.jpg"
    eagle_image = eagle / "images" / "eagle-photo.info" / "Eagle #100%.jpg"
    local_thumb, eagle_thumb = _photo(local_image), _photo(eagle_image)
    monkeypatch.setattr(item_db, "ITEM_DB_PATH", str(tmp_path / "item_db.sqlite3"))

    for module in (config, fs_media):
        monkeypatch.setattr(module, 'DB_route_external', str(local))
        monkeypatch.setattr(module, 'DB_route_internal', str(local))
    monkeypatch.setattr(eagle_integration, "_get_eagle_library_path", lambda: str(eagle))
    monkeypatch.setattr(eagle_integration.EG, "EAGLE_list_items", lambda **_: {
        "status": "success", "data": [{"id": "eagle-photo", "name": eagle_image.stem, "ext": "jpg"}],
    })
    monkeypatch.setattr('src.flowinone.web.common.compute_feature_flags', lambda: {'db': True, 'eagle': True})
    monkeypatch.setattr('src.flowinone.catalog.blueprint.is_eagle_available', lambda: True)
    monkeypatch.setattr('src.flowinone.catalog.eagle_library.EagleLibraryService.visibility', lambda self: {'allowed': True})
    monkeypatch.setattr('src.flowinone.catalog.folders.get_eagle_catalog_folders', lambda **_: ('legacy', {}))
    path = tmp_path / "catalog.sqlite3"
    db = get_resource_database(path)
    app = create_app({"TESTING": True, "FLOWINONE_RESOURCE_DB_PATH": str(path)})
    sync = CatalogSyncService(db)
    with db.write_transaction() as conn:
        relative = local_image.relative_to(local).as_posix()
        sync._upsert(conn, identity_key="local-photo", source_kind="local", source_key="local-photo",
                     source_path=relative, item_type="image", title="Cover local",
                     detail_uri=f"/image/{quote(relative)}?src=external")
        sync._upsert(conn, identity_key="eagle-photo", source_kind="eagle", source_key="eagle-photo",
                     item_type="image", title="Cover eagle", detail_uri="/EAGLE_image/eagle-photo/",
                     thumbnail_ref=f"/serve_image/{eagle_image}")
    return app, (local_image, local_thumb), (eagle_image, eagle_thumb)


def _card(page, title):
    soup = BeautifulSoup(page.data, "html.parser")
    return soup.select_one(f'.gallery-card[data-name="{title.lower()}"]')


def test_local_folder_pages_use_index_and_only_list_the_open_directory(covers, monkeypatch):
    app, (original, _), _ = covers
    board = original.parent
    root = board.parent
    indexed_image = board / "#Indexed" / "photo.jpg"
    thumbnail = _photo(indexed_image)
    _photo(board / "Unindexed" / "deep" / "photo.jpg")
    item_db.update_item_database(str(root))
    with item_db._get_db_connection() as conn:
        conn.execute("UPDATE items SET thumbnail_route=? WHERE relative_path='Board'", (
            _build_thumbnail_route(indexed_image),
        ))
        conn.execute("UPDATE items SET thumbnail_route=? WHERE relative_path='Board/#Indexed/photo.jpg'", (
            _build_file_route(str(thumbnail), "external"),
        ))

    listdir = os.listdir
    walk = os.walk
    scandir = os.scandir
    listed = []

    def media_path(path):
        return not isinstance(path, int) and Path(os.fsdecode(path or ".")).is_relative_to(root)

    def track_listdir(path="."):
        if media_path(path):
            listed.append(Path(os.fsdecode(path)))
        return listdir(path)

    def forbid_media_walk(path, *args, **kwargs):
        assert not media_path(path), f"recursive scan of {path}"
        return walk(path, *args, **kwargs)

    def forbid_media_scandir(path="."):
        assert not media_path(path), f"unexpected directory enumeration of {path}"
        return scandir(path)

    monkeypatch.setattr(os, "listdir", track_listdir)
    monkeypatch.setattr(os, "walk", forbid_media_walk)
    monkeypatch.setattr(os, "scandir", forbid_media_scandir)
    client = app.test_client()
    source = client.get("/folders/?src=external")
    directory = client.get("/both/Board/?src=external")
    assert source.status_code == directory.status_code == 200
    board_cover = _card(source, "Board").select_one(".gallery-card-media img")["src"]
    indexed_cover = _card(directory, "#Indexed").select_one(".gallery-card-media img")["src"]
    assert _card(directory, "Unindexed").select_one(".gallery-card-media img")["src"] == "/static/collection_non_h.svg"
    assert board_cover.endswith("?fallback=placeholder")
    for cover in (board_cover, indexed_cover):
        assert client.get(cover).data == thumbnail.read_bytes()
    thumbnail.unlink()
    for cover in (board_cover, indexed_cover):
        response = client.get(cover)
        assert response.status_code == 200 and response.mimetype == "image/svg+xml"
    assert listed == [root, board]


def test_local_folder_pages_without_item_index_use_placeholder_without_creating_database(covers):
    app = covers[0]
    response = app.test_client().get("/folders/?src=external")
    assert response.status_code == 200
    assert _card(response, "Board").select_one(".gallery-card-media img")["src"] == "/static/collection_non_h.svg"
    assert not Path(item_db.ITEM_DB_PATH).exists()


def test_local_folder_cover_respects_visibility_of_its_indexed_media(covers):
    app, (original, _), _ = covers
    root = original.parent.parent
    image = original.parent / "#Owned" / "cover.jpg"
    thumb = _photo(image)
    item_db.update_item_database(str(root))
    with item_db._get_db_connection() as conn:
        conn.execute("UPDATE items SET thumbnail_route=? WHERE relative_path='Board/#Owned/cover.jpg'", (
            _build_file_route(str(thumb), "external"),
        ))
    db = get_resource_database(Path(app.config["FLOWINONE_RESOURCE_DB_PATH"]))
    sync = CatalogSyncService(db)
    with db.write_transaction() as conn:
        owner = sync._upsert(
            conn, identity_key="protected-cover", source_kind="local", source_key="protected-cover",
            source_path="Board/#Owned/cover.jpg", item_type="image", title="Protected",
            detail_uri="/image/Board/%23Owned/cover.jpg?src=external",
        )
    client = app.test_client()
    path = "/both/Board/?src=external"
    assert _card(client.get(path), "#Owned").select_one(".gallery-card-media img")["src"].startswith("/serve_thumbnail/")
    CatalogService(db).record_event(owner, "hide")
    assert _card(client.get(path), "#Owned").select_one(".gallery-card-media img")["src"] == "/static/collection_non_h.svg"


@pytest.mark.parametrize(("source", "grid", "title", "image_index"), [
    ("local", "/both/Board/?src=external", "Local #100%.jpg", 1),
    ("eagle", "/EAGLE_stream/", "Eagle #100%", 2),
])
def test_search_and_source_grid_request_existing_thumbnails(covers, source, grid, title, image_index):
    app = covers[0]
    original, thumbnail = covers[image_index]
    client = app.test_client()
    search = client.get(f"/navigator/?q=Cover&source={source}&scope=all")
    grid_response = client.get(grid)
    assert search.status_code == grid_response.status_code == 200

    cards = [_card(search, f"Cover {source}"), _card(grid_response, title)]
    for card in cards:
        cover = card.select_one(".gallery-card-media img")
        assert cover["loading"] == "lazy"
        assert cover["src"].startswith("/serve_thumbnail/")
        response = client.get(cover["src"])
        assert response.status_code == 200
        assert response.data == thumbnail.read_bytes()
        assert len(response.data) < original.stat().st_size
        assert card.select_one("[data-media-src]")["data-media-src"] != cover["src"]

    thumbnail.unlink()
    for card in cards:
        response = client.get(card.select_one(".gallery-card-media img")["src"])
        assert response.mimetype == "image/svg+xml"


def test_gallery_missing_cover_is_generated_by_worker(covers, monkeypatch, tmp_path):
    from src.flowinone.resource_library.jobs import JobQueue
    from src.flowinone.resource_library.worker import ResourceWorker

    app, (original, thumbnail), _ = covers
    thumbnail.unlink()
    monkeypatch.setenv('FLOWINONE_DATA_DIR', str(tmp_path / 'data'))
    client = app.test_client()
    url = _build_thumbnail_route(original, fallback_to_original=False)
    for _ in range(2):
        response = client.get(url)
        assert response.mimetype == 'image/svg+xml'
        assert response.cache_control.max_age == 0
    db = get_resource_database(Path(app.config['FLOWINONE_RESOURCE_DB_PATH']))
    queue = JobQueue(db)
    assert len(queue.list_active('catalog_image_thumbnail')) == 1
    assert ResourceWorker(db).run_until_idle() == 1
    response = client.get(url)
    assert response.mimetype == 'image/webp'
    assert len(response.data) < original.stat().st_size
    assert not queue.list_active('catalog_image_thumbnail')

    Image.new('RGB', (900, 1600), 'red').save(original)
    assert client.get(url).mimetype == 'image/svg+xml'
    assert ResourceWorker(db).run_until_idle() == 1
    assert client.get(url).mimetype == 'image/webp'


def test_cover_route_uses_video_poster_and_ignores_out_of_root_symlinks(covers, tmp_path):
    app, (original, thumbnail), _ = covers
    client = app.test_client()
    outside = tmp_path / "outside.png"
    thumbnail.rename(outside)
    thumbnail.symlink_to(outside)
    assert client.get(_build_thumbnail_route(outside)).status_code == 403
    assert client.get(_build_thumbnail_route(original)).data == original.read_bytes()

    video = original.with_name("clip.mov")
    video.write_bytes(b"video fixture")
    cover = _build_thumbnail_route(video)
    poster = video.with_name("clip_thumbnail.png")
    poster.write_bytes(outside.read_bytes())
    assert client.get(cover).data == poster.read_bytes()
    poster.unlink()
    assert client.get(cover).mimetype == "image/svg+xml"
