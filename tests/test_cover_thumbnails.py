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
    source = client.get("/folders/?src=external&mode=nsfw")
    directory = client.get("/both/Board/?src=external&mode=nsfw")
    assert source.status_code == directory.status_code == 200
    board_cover = _card(source, "Board").select_one(".gallery-card-media img")["src"]
    indexed_cover = _card(directory, "#Indexed").select_one(".gallery-card-media img")["src"]
    assert _card(directory, "Unindexed").select_one(".gallery-card-media img")["src"] == "/static/collection_nsfw.svg"
    assert board_cover.endswith("?fallback=placeholder")
    for cover in (board_cover, indexed_cover):
        assert client.get(cover).data == thumbnail.read_bytes()
    thumbnail.unlink()
    for cover in (board_cover, indexed_cover):
        response = client.get(cover)
        assert response.mimetype == "image/jpeg"
        assert response.data == indexed_image.read_bytes()
    assert listed == [root, board]


def test_local_folder_pages_without_item_index_use_placeholder_without_creating_database(covers):
    app = covers[0]
    response = app.test_client().get("/folders/?src=external&mode=nsfw")
    assert response.status_code == 200
    assert _card(response, "Board").select_one(".gallery-card-media img")["src"] == "/static/collection_nsfw.svg"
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
    path = "/both/Board/?src=external&mode=nsfw"
    assert _card(client.get(path), "#Owned").select_one(".gallery-card-media img")["src"].startswith("/serve_thumbnail/")
    CatalogService(db).record_event(owner, "hide")
    assert _card(client.get(path), "#Owned").select_one(".gallery-card-media img")["src"] == "/static/collection_nsfw.svg"


@pytest.mark.parametrize(("source", "grid", "title", "image_index"), [
    ("local", "/both/Board/?src=external&mode=nsfw", "Local #100%.jpg", 1),
    ("eagle", "/EAGLE_stream/", "Eagle #100%", 2),
])
def test_search_and_source_grid_request_existing_thumbnails(covers, source, grid, title, image_index):
    app = covers[0]
    original, thumbnail = covers[image_index]
    client = app.test_client()
    mode = 'nsfw'
    search = client.get(f"/navigator/?q=Cover&source={source}&scope=all&mode={mode}")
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
        assert response.mimetype == "image/jpeg"
        assert response.data == original.read_bytes()


def test_external_folder_links_reach_native_files_and_posters(covers, monkeypatch):
    """Follow rendered links on each OS, including drive letters and URL punctuation."""
    app, (original, _), _ = covers
    root = original.parent.parent
    folder = root / '#影片 收藏'
    photo = folder / '封面 #1+2.jpg'
    thumbnail = _photo(photo)
    clip = folder / '片段 #3+4.mp4'
    clip.write_bytes(b'local-video')
    poster = folder / '片段 #3+4_thumbnail.png'
    Image.new('RGB', (80, 45), 'blue').save(poster)
    for module in (config, fs_media):
        monkeypatch.setattr(module, 'DB_route_internal', str(root.parent / 'other'))
    item_db.update_item_database(str(root))
    client = app.test_client()
    listing = client.get('/folders/?src=external&mode=nsfw')
    link = _card(listing, folder.name).select_one('.gallery-card-media')['href']
    gallery = client.get(link, follow_redirects=True)
    assert gallery.status_code == 200
    for media, preview, selector in (
        (photo, thumbnail, '[data-viewer-image]'),
        (clip, poster, '.video-watch-stage video'),
    ):
        card = _card(gallery, media.name)
        cover = client.get(card.select_one('.gallery-card-media img')['src'])
        assert cover.status_code == 200 and cover.data == preview.read_bytes()
        detail = client.get(card.select_one('h3 a')['href'], follow_redirects=True)
        assert detail.status_code == 200
        src = BeautifulSoup(detail.data, 'html.parser').select_one(selector)['src']
        response = client.get(src, follow_redirects=True)
        assert response.status_code == 200 and response.data == media.read_bytes()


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
        assert response.mimetype == 'image/jpeg'
        assert response.data == original.read_bytes()
        assert response.cache_control.max_age == 0
    db = get_resource_database(Path(app.config['FLOWINONE_RESOURCE_DB_PATH']))
    queue = JobQueue(db)
    assert len(queue.list_active('catalog_image_thumbnail')) == 1
    assert ResourceWorker(db).run_until_idle() == 1
    response = client.get(url)
    assert response.mimetype == 'image/webp'
    assert len(response.data) < original.stat().st_size
    assert not queue.list_active('catalog_image_thumbnail')

    Image.new('RGB', (900, 1601), 'red').save(original)
    assert client.get(url).mimetype == 'image/jpeg'
    assert ResourceWorker(db).run_until_idle() == 1
    assert client.get(url).mimetype == 'image/webp'


def test_eagle_album_prefers_native_cover_then_cache_then_small_original(covers, monkeypatch, tmp_path):
    from src.flowinone.catalog.media_thumbnails import generated_image_cover, image_fingerprint
    from src.flowinone.catalog.presentation import _card_thumbnail
    from src.flowinone.resource_library.jobs import JobQueue

    app, _, (original, sidecar) = covers
    monkeypatch.setenv('FLOWINONE_DATA_DIR', str(tmp_path / 'data'))
    reference = _build_thumbnail_route(original)
    origin = {'source_kind': 'eagle'}
    urls = [_card_thumbnail({'item_type': kind, 'thumbnail_ref': reference}, origin, {}, album_reading=reading)
            for kind, reading in [('album', False), ('image', True)]]
    assert urls == [reference + '?fallback=album'] * 2
    client = app.test_client()

    Image.new('RGB', (1600, 900), 'red').save(original)
    # Trailing data leaves the JPEG dimensions intact and hits the byte limit exactly.
    original.write_bytes(original.read_bytes().ljust(256 * 1024, b'\0'))
    generated = generated_image_cover(original, image_fingerprint(original))
    generated.parent.mkdir(parents=True)
    Image.new('RGB', (120, 96), 'green').save(generated)
    Image.new('RGB', (120, 96), 'blue').save(sidecar, format='WEBP')
    assert client.get(urls[0]).mimetype == 'image/webp'
    assert client.get(urls[0]).data == sidecar.read_bytes()

    sidecar.write_bytes(b'corrupt thumbnail')
    response = client.get(urls[1])
    assert response.mimetype == 'image/webp'
    assert response.data == generated.read_bytes()

    generated.unlink()
    response = client.get(urls[0])
    assert response.mimetype == 'image/jpeg'
    assert response.data == original.read_bytes()
    assert response.cache_control.max_age == 0
    assert 'Server-Timing' not in response.headers
    db = get_resource_database(Path(app.config['FLOWINONE_RESOURCE_DB_PATH']))
    queue = JobQueue(db)
    assert not queue.list_active('catalog_image_thumbnail')

    original.write_bytes(b'corrupt original')
    response = client.get(urls[0])
    assert response.mimetype == 'image/svg+xml'
    assert response.headers['Server-Timing'] == 'album-thumbnail-pending'
    job, = queue.list_active('catalog_image_thumbnail')
    queue.claim('first')
    assert queue.fail(job['id'], 'unreadable image', owner='first') == 'retry'
    with db.write_transaction() as conn:
        conn.exec_driver_sql("UPDATE processing_jobs SET run_after='2000-01-01' WHERE id=?", (job['id'],))
    queue.claim('second')
    assert queue.fail(job['id'], 'unreadable image', owner='second') == 'failed'
    assert 'Server-Timing' not in client.head(urls[0]).headers
    assert not queue.list_active('catalog_image_thumbnail')


@pytest.mark.parametrize(('dimensions', 'minimum_bytes'), [((900, 1601), 0), ((900, 1200), 256 * 1024 + 1)])
def test_eagle_album_displays_large_original_while_its_cover_is_queued(covers, monkeypatch, tmp_path, dimensions, minimum_bytes):
    from src.flowinone.resource_library.jobs import JobQueue
    from src.flowinone.resource_library.worker import ResourceWorker

    app, _, (original, sidecar) = covers
    monkeypatch.setenv('FLOWINONE_DATA_DIR', str(tmp_path / 'data'))
    sidecar.unlink()
    Image.new('RGB', dimensions, 'red').save(original)
    if minimum_bytes:
        original.write_bytes(original.read_bytes().ljust(minimum_bytes, b'\0'))
    else:
        assert original.stat().st_size < 256 * 1024

    client = app.test_client()
    url = _build_thumbnail_route(original) + '?fallback=album'
    for method in (client.get, client.head):
        response = method(url)
        assert response.mimetype == 'image/jpeg'
        assert response.cache_control.max_age == 0
        assert response.headers['Server-Timing'] == 'album-thumbnail-pending'
    db = get_resource_database(Path(app.config['FLOWINONE_RESOURCE_DB_PATH']))
    queue = JobQueue(db)
    assert len(queue.list_active('catalog_image_thumbnail')) == 1
    assert ResourceWorker(db).run_until_idle() == 1
    response = client.get(url)
    assert response.mimetype == 'image/webp'
    assert 'Server-Timing' not in response.headers
    response = client.head(url)
    assert response.mimetype == 'image/webp'
    assert 'Server-Timing' not in response.headers
    response = client.get(url.partition('?')[0], query_string={'fallback': 'album', 'thumbnail_version': response.headers['ETag']})
    assert response.mimetype == 'image/webp'
    assert len(response.data) < original.stat().st_size
    assert not queue.list_active('catalog_image_thumbnail')


def test_eagle_stream_and_legacy_cover_find_renamed_original(covers, monkeypatch):
    app, _, (original, sidecar) = covers
    legacy_url = _build_thumbnail_route(original, fallback_to_original=False)
    renamed = original.with_name('Renamed #100%.jpg')
    original.rename(renamed)
    sidecar.unlink()
    monkeypatch.setattr(eagle_integration.EG, 'EAGLE_list_items', lambda **_: {
        'status': 'success', 'data': [{'id': 'eagle-photo', 'name': original.stem,
                                      'fileName': renamed.name, 'ext': 'jpg'}],
    })

    client = app.test_client()
    page = client.get('/EAGLE_stream/')
    cover = _card(page, original.stem).select_one('.gallery-card-media img')['src']
    assert cover == _build_thumbnail_route(renamed, fallback_to_original=False)
    for url in (cover, legacy_url):
        response = client.get(url)
        assert response.mimetype == 'image/jpeg'
        assert response.data == renamed.read_bytes()


def test_video_first_request_can_generate_and_reuse_a_poster(covers, monkeypatch, tmp_path):
    import shutil
    import subprocess

    ffmpeg = shutil.which('ffmpeg')
    if not ffmpeg:
        pytest.skip('ffmpeg is required to generate a video cover')
    app, (original, _), _ = covers
    monkeypatch.setenv('FLOWINONE_DATA_DIR', str(tmp_path / 'data'))
    folder = original.parent.parent / 'Video only'
    indexed = folder / '#Indexed'
    indexed.mkdir(parents=True)
    clip = indexed / 'clip.mp4'
    subprocess.run([ffmpeg, '-v', 'error', '-f', 'lavfi', '-i', 'color=c=blue:s=64x48:d=0.2',
                    '-c:v', 'mpeg4', str(clip)], check=True, timeout=10)
    monkeypatch.setattr(item_db, '_generate_video_thumbnail', lambda _: None)
    item_db.update_item_database(str(folder.parent))
    client = app.test_client()
    cover = _build_thumbnail_route(clip)
    folder_card = _card(client.get('/folders/?src=external&mode=nsfw'), folder.name)
    assert folder_card.select_one('.gallery-card-media img')['src'].split('?')[0] == cover
    response = client.get(cover)
    assert response.mimetype == 'image/jpeg'
    assert list((tmp_path / 'data').rglob('*.jpg'))
    assert client.get(cover, headers={'If-None-Match': response.headers['ETag']}).status_code == 304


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


def test_eagle_folder_covers_respect_custom_cover_visibility_and_descendants(covers, monkeypatch, tmp_path):
    app, _, _ = covers
    eagle = tmp_path / 'Eagle.library'
    folders = [
        {'id': 'parent', 'name': 'Parent', 'children': [{'id': 'child', 'name': 'Child'}]},
        {'id': 'manual', 'name': 'Manual', 'coverId': 'preferred'},
        {'id': 'empty', 'name': 'Empty'},
        {'id': 'broken', 'name': 'Broken', 'coverId': 'missing'},
    ]
    monkeypatch.setattr(eagle_integration, '_get_eagle_library_info', lambda: {
        'status': 'success', 'data': {'id': 'fixture-library', 'path': str(eagle), 'folders': folders},
    })
    monkeypatch.setattr('src.flowinone.catalog.folders.get_eagle_catalog_folders', eagle_integration.get_eagle_catalog_folders)
    requests = []

    def list_items(**kwargs):
        requests.append(kwargs)
        return {'status': 'success', 'data': []}

    monkeypatch.setattr(eagle_integration.EG, 'EAGLE_list_items', list_items)
    database = get_resource_database(Path(app.config['FLOWINONE_RESOURCE_DB_PATH']))
    sync = CatalogSyncService(database)
    assets = {}
    with database.write_transaction() as conn:
        for key, title, folder in [('child-cover', '01', 'child'), ('preferred', '02', 'manual'),
                                   ('auto', '01', 'manual'), ('missing', '01', 'broken'),
                                   ('recovery', '02', 'broken')]:
            path = eagle / 'images' / f'{key}.info' / f'{title} %20 #+.jpg'
            poster = _photo(path) if key != 'missing' else None
            item_id = sync._upsert(conn, identity_key=key, source_kind='eagle', source_key=key,
                                  title=title, item_type='image', metadata={'folders': [folder]},
                                  thumbnail_ref=_build_thumbnail_route(path), detail_uri=f'/EAGLE_image/{key}/')
            assets[key] = (item_id, poster)

    client = app.test_client()

    def assert_cover(page, title, key):
        thumbnail = _card(page, title).select_one('.gallery-card-media img')['src']
        if key is None:
            assert thumbnail == '/static/collection_general.svg'
        else:
            assert thumbnail.endswith('?fallback=album'), (title, thumbnail)
            assert client.get(thumbnail).data == assets[key][1].read_bytes()

    page = client.get('/EAGLE_folders/?mode=general')
    assert page.status_code == 200
    assert not requests
    for folder, key in [('Parent', 'child-cover'), ('Manual', 'preferred'), ('Broken', 'recovery'), ('Empty', None)]:
        assert_cover(page, folder, key)
    assert_cover(client.get('/EAGLE_folder/parent/?mode=general'), 'Child', 'child-cover')
    assert len(requests) == 1
    child = BeautifulSoup(client.get('/EAGLE_folder/child/?mode=general').data, 'html.parser')
    assert [link['href'] for link in child.select('nav[aria-label="管理路徑"] a')] == [
        '/EAGLE_folders/', '/EAGLE_folder/parent/',
    ]

    CatalogService(database).record_event(assets['preferred'][0], 'hide')
    assert_cover(client.get('/EAGLE_folders/?mode=general'), 'Manual', 'auto')
    monkeypatch.setattr(eagle_integration.EG, 'EAGLE_get_smart_folders', lambda: {
        'status': 'success', 'data': [{'id': 'smart', 'name': 'Smart'}],
    })
    monkeypatch.setattr(eagle_integration.EG, 'EAGLE_get_smart_folder_items', lambda *_, **__: {
        'status': 'success', 'data': [{'id': key, 'name': f'{title} %20 #+', 'ext': 'jpg'}
                                     for key, title in [('preferred', '02'), ('auto', '01')]],
    })
    assert_cover(client.get('/EAGLE_smart_folders/?mode=general'), 'Smart', 'auto')


def test_media_thumbnail_routes_keep_literal_percent_and_serve_native_poster_for_shortcuts(covers):
    app, (original, _), _ = covers
    encoded_path = original.with_name('literal %20 #+ music.jpg')
    _photo(encoded_path)
    client = app.test_client()
    assert client.get(_build_file_route(encoded_path, 'external')).data == encoded_path.read_bytes()

    shortcut = original.with_name('shortcut.url')
    shortcut.write_text('[InternetShortcut]\nURL=https://example.test/', encoding='utf-8')
    url = _build_thumbnail_route(shortcut, fallback_to_original=False)
    assert client.get(url).mimetype == 'image/svg+xml'
    poster = shortcut.with_name('shortcut_thumbnail.png')
    Image.new('RGB', (40, 30), 'orange').save(poster, format='WEBP')
    response = client.get(url)
    assert response.mimetype == 'image/webp'
    assert response.data == poster.read_bytes()


def test_local_thumbnail_resolves_moved_library_from_indexed_relative_path(covers, tmp_path):
    from sqlalchemy import text

    app, (original, thumbnail), _ = covers
    db = get_resource_database(Path(app.config['FLOWINONE_RESOURCE_DB_PATH']))
    old = tmp_path / 'old library' / original.name
    with db.engine.begin() as conn:
        conn.execute(text("UPDATE catalog_items SET thumbnail_ref=:ref WHERE title='Cover local'"),
                     {'ref': _build_file_route(old, 'external')})

    client = app.test_client()
    page = client.get('/navigator/?q=Cover&source=local&scope=all&mode=nsfw')
    url = _card(page, 'Cover local').select_one('.gallery-card-media img')['src']
    assert client.get(url).data == thumbnail.read_bytes()
    original.unlink()
    thumbnail.unlink()
    page = client.get('/navigator/?q=Cover&source=local&scope=all&mode=nsfw')
    url = _card(page, 'Cover local').select_one('.gallery-card-media img')['src']
    response = client.get(url)
    assert response.status_code == 200 and response.mimetype == 'image/svg+xml'
