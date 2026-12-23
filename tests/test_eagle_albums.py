"""Eagle folders are searchable albums; their direct images remain independent."""

import copy
import hashlib
import json
import os
from pathlib import Path
from threading import Thread
from urllib.parse import parse_qs, urlencode, urlsplit

from bs4 import BeautifulSoup
import pytest
from sqlalchemy import text
from werkzeug.serving import make_server

from run import create_app
from src.eagle_api.models import EaglePage
from src.flowinone.catalog import eagle_sync, eagle_library
from src.flowinone.catalog.albums import album_source_key
from src.flowinone.catalog.browse import CatalogService
from src.flowinone.catalog.eagle_library import EagleLibraryService
from src.flowinone.catalog.query import CatalogQuery
from src.flowinone.catalog.reading import ReadingService
from src.flowinone.catalog.sync import CatalogSyncService
from src.flowinone.resource_library.database import get_resource_database

TITLE = "夏日森林自然攝影作品"


@pytest.fixture
def albums(tmp_path, monkeypatch, automatic_local):
    source = {"identity": "album-library", "name": "Albums", "version": "1"}
    signature = hashlib.sha256(source["identity"].encode()).hexdigest()
    folders = {
        "parent": {"name": "分類", "parent_id": None, "description": ""},
        "work": {"name": TITLE, "parent_id": "parent", "description": "拍攝筆記"},
        "child": {"name": "另一章", "parent_id": "work", "description": ""},
        "empty": {"name": "空資料夾", "parent_id": None, "description": ""},
        "videos": {"name": "影片資料夾", "parent_id": None, "description": ""},
    }
    items = [{"id": f"page-{page}", "name": f"{page}.jpg", "media_type": "image", "ext": "jpg",
              "folders": ["work"], "tags": ["nature"] if page == 2 else [],
              "thumbnail_route": f"/static/default_thumbnail.svg?page={page}",
              "captured_at": "2026-10-01", "modified_at": "1"}
             for page in range(100, 0, -1)]
    items.extend([
        {"id": "child-page", "name": "child.jpg", "media_type": "image", "folders": ["child"]},
        {"id": "loose", "name": "loose.jpg", "media_type": "image", "folders": []},
        {"id": "video", "name": "video", "media_type": "video", "folders": ["work", "videos"]},
    ])
    folder_calls = []

    def folder_snapshot(*, detailed=False):
        folder_calls.append(detailed)
        data = copy.deepcopy(folders) if detailed else {key: value["name"] for key, value in folders.items()}
        return hashlib.sha256(source["identity"].encode()).hexdigest(), data

    def page(offset=0, limit=500):
        return EaglePage(items=copy.deepcopy(items[offset:offset + limit]), total=len(items), offset=offset, limit=limit)

    for module in (eagle_sync, eagle_library):
        monkeypatch.setattr(module, "get_eagle_catalog_source", lambda **_: dict(source))
        monkeypatch.setattr(module, "get_eagle_catalog_page", page)
        monkeypatch.setattr(module, "get_eagle_catalog_folders", folder_snapshot)
    monkeypatch.setattr("src.flowinone.catalog.targets.get_eagle_catalog_folders", folder_snapshot)
    monkeypatch.setattr("src.flowinone.catalog.folders.get_eagle_catalog_folders", folder_snapshot)
    monkeypatch.setattr("src.flowinone.catalog.blueprint.is_eagle_available", lambda: True)
    monkeypatch.setattr("src.flowinone.web.common.is_eagle_available", lambda: True)
    monkeypatch.setattr("src.flowinone.web.common.has_chrome_bookmarks", lambda: False)
    monkeypatch.setattr("src.flowinone.web.common.has_db_main", lambda: False)
    app = create_app({"TESTING": True, "FLOWINONE_CATALOG_SYNC_INLINE": False,
                      "FLOWINONE_RESOURCE_DB_PATH": str(tmp_path / "albums.db"),
                      "FLOWINONE_RESOURCE_LINK_THUMBNAILS": False})
    db = get_resource_database(Path(app.config["FLOWINONE_RESOURCE_DB_PATH"]), migrate=True)
    sync, catalog = CatalogSyncService(db), CatalogService(db)
    library = EagleLibraryService(db)
    library.pin(source["identity"])
    from src.flowinone.catalog.modes import ModeService
    ModeService(db).set_library_mode(signature, '')
    result = sync.sync(["eagle"])["eagle"]
    assert result["status"] == "complete", result
    return app, app.test_client(), db, sync, catalog, source, folders, items, signature, folder_calls


def album(catalog, **query):
    page = catalog.list(CatalogQuery.create(media="album", sources=["eagle"], q=TITLE, **query))
    assert page["total_estimate"] == 1
    return page["items"][0]


def test_image_sequence_preserves_single_album_membership_and_natural_order(albums):
    _app, client, db, sync, catalog, source, folders, items, signature, _calls = albums
    query = CatalogQuery.create(channel='album', album_reading=True, sources=['eagle'],
        target=f'eagle_folder:{signature}:work', mode='general', sort='page_order')
    sequence = catalog.image_sequence(query)
    assert [catalog.get(item_id)['title'] for item_id in sequence] == [f'{index}.jpg' for index in range(1, 101)]
    response = client.get('/api/catalog/image-sequence', query_string={
        'channel': 'album', 'album_reading': '1', 'source': 'eagle',
        'target': query.target, 'sort': 'page_order', 'mode': 'general'})
    assert response.status_code == 200
    assert response.json['ids'] == sequence


def test_classification_common_tags_counts_overrides_and_inheritance(albums):
    from src.flowinone.catalog.classification import ClassificationService
    _app, _client, db, sync, catalog, _source, folders, items, *_rest = albums
    for row in items:
        if 'work' in row.get('folders', []):
            row['tags'] = ['共同', *row.get('tags', [])]
            row['description'] = '國家：日本\n有無碼：有碼'
            if row['id'] == 'page-2':
                row['description'] += '\n出演者：'
            row['original_url'] = 'https://example.com/work'
    folders['work']['description'] = '出演者：整本人物'
    sync.sync(['eagle'])
    work = album(catalog)
    assert work['tags'] == ['共同']
    info = work['classification']
    assert info['member_count'] == 101  # 100 images plus the directly contained video.
    assert info['tags']['members'] == [{'name': 'nature', 'count': 1, 'total': 101}, {'name': '共同', 'count': 101, 'total': 101}]
    assert info['common']['country']['values'] == ['日本']
    assert info['own']['people']['values'] == ['整本人物']
    with db.engine.connect() as conn:
        child_id = conn.execute(text("SELECT id FROM catalog_items WHERE identity_key='eagle:page-2'")).scalar_one()
    child = catalog.get(child_id)
    assert child['classification']['inherited']['people']['values'] == ['整本人物']
    service = ClassificationService(db)
    service.update(child_id, {'censorship': ['無碼'], 'people': []})
    service.replace_tags(work['id'], ['整本標籤'])
    changed = catalog.get(work['id'])['classification']
    assert 'censorship' not in changed['common']
    assert changed['member_fields']['censorship']['mixed']
    assert changed['tags']['own'] == ['整本標籤']
    assert catalog.get(child_id)['classification']['inherited'] == {}
    assert catalog.get(child_id)['classification']['fields']['people']['values'] == []
    sync.sync(['eagle'])
    assert catalog.get(child_id)['classification']['own']['censorship']['values'] == ['無碼']


def test_missing_member_metadata_is_not_common_and_membership_refreshes(albums):
    from src.flowinone.catalog.classification import ClassificationService
    _app, _client, db, sync, catalog, _source, _folders, items, *_rest = albums
    work = album(catalog)
    with db.engine.connect() as conn:
        child_id = conn.execute(text("SELECT id FROM catalog_items WHERE identity_key='eagle:page-2'")).scalar_one()
    ClassificationService(db).update(child_id, {'country': ['日本']})
    info = catalog.get(work['id'])['classification']
    assert info['member_fields']['country']['missing'] == 100
    assert 'country' not in info['common']
    items[:] = [row for row in items if row['id'] != 'page-2']
    sync.sync(['eagle'])
    info = catalog.get(work['id'])['classification']
    assert info['member_count'] == 100
    assert not info['tags']['members']
    assert 'country' not in info['member_fields']


def test_tag_rules_sync_common_fields_and_retract_changed_tags(albums):
    _app, _client, db, sync, catalog, _source, _folders, items, *_rest = albums
    for row in items:
        if 'work' in row.get('folders', []):
            row['tags'] = ['日本', 'uncensored']
    sync.sync(['eagle'])
    work = album(catalog)
    assert work['classification']['own'] == {}
    assert work['classification']['common']['country']['values'] == ['日本']
    assert work['classification']['common']['censorship']['values'] == ['無碼']
    assert catalog.list(CatalogQuery.create(media='album', q=TITLE,
        attribute=['country=日本', 'censorship=無碼']))['total_estimate'] == 1
    next(row for row in items if row['id'] == 'page-2')['tags'] = ['Japanese']
    sync.sync(['eagle'])
    work = album(catalog)
    assert work['classification']['own'] == {}
    assert 'country' not in work['classification']['common']
    assert work['classification']['member_fields']['country']['missing'] == 1
    with db.engine.connect() as conn:
        child_id = conn.execute(text("SELECT id FROM catalog_items WHERE identity_key='eagle:page-2'")).scalar_one()
    assert catalog.get(child_id)['classification']['own'] == {}


def test_classification_filters_respect_common_inherited_empty_and_member_scope(albums):
    from src.flowinone.catalog.classification import ClassificationService
    from src.flowinone.catalog.inventory import InventoryService
    _app, client, db, sync, catalog, _source, folders, items, *_rest = albums
    for row in items:
        if 'work' in row.get('folders', []):
            row['description'] = '國家：日本\n有無碼：有碼'
    folders['work']['description'] = '人物：整本人物'
    sync.sync(['eagle'])
    work = album(catalog)
    service = ClassificationService(db)
    query = dict(media='album', q=TITLE, attribute=['country=日本', 'censorship=有碼'])
    assert catalog.list(CatalogQuery.create(**query))['total_estimate'] == 1
    assert InventoryService(db).overview({'type': 'album', 'attribute': query['attribute']})['total'] == 1
    assert client.get('/api/catalog/items', query_string=[('media', 'album'), ('attribute', 'country=日本'), ('attribute', 'censorship=有碼')]).json['total_estimate'] == 1
    with db.engine.connect() as conn:
        child = conn.execute(text("SELECT id FROM catalog_items WHERE identity_key='eagle:page-2'")).scalar_one()
    service.update(child, {'country': ['台灣'], 'people': []})
    assert catalog.list(CatalogQuery.create(**query))['total_estimate'] == 0
    assert catalog.list(CatalogQuery.create(**query, attribute_scope='members'))['total_estimate'] == 1
    assert child not in {i['id'] for i in catalog.list(CatalogQuery.create(attribute=['people=整本人物'], limit=100))['items']}
    service.update(work['id'], {'country': ['美國']})
    assert catalog.list(CatalogQuery.create(media='album', attribute=['country=美國']))['total_estimate'] == 1
    assert catalog.list(CatalogQuery.create(media='album', attribute=['country=日本']))['total_estimate'] == 0
    service.update(work['id'], {'country': []})
    assert catalog.list(CatalogQuery.create(media='album', attribute=['country=美國']))['total_estimate'] == 0


def test_direct_image_folders_are_albums_with_stable_covers_and_no_copied_members(albums):
    _app, _client, db, _sync, catalog, _source, _folders, _items, _sig, calls = albums
    assert calls == [True, True, True]
    page = catalog.list(CatalogQuery.create(media="album", sources=["eagle"]))
    assert {item["title"] for item in page["items"]} == {TITLE, "另一章"}
    work = album(catalog)
    assert work["item_type"] == "album"
    assert work["thumbnail_ref"].endswith("?page=1")
    assert catalog.list(CatalogQuery.create(media="image"))["total_estimate"] == 102
    assert catalog.list(CatalogQuery.create(media="video"))["total_estimate"] == 1
    assert catalog.list(CatalogQuery.create())["total_estimate"] == 3
    with db.engine.connect() as conn:
        origin = conn.execute(text("SELECT metadata_json FROM catalog_origins WHERE catalog_item_id=:id"), {"id": work["id"]}).scalar()
    metadata = json.loads(origin)
    assert metadata["image_count"] == 100
    assert "folders" not in metadata


@pytest.mark.parametrize("query", [TITLE, "森林", "自然攝影", "夏日 作品", "作品 夏日"])
def test_chinese_title_search_finds_one_album_before_pagination(albums, query):
    _app, client, _db, _sync, catalog, *_rest = albums
    page = catalog.list(CatalogQuery.create(q=query, media="album", sort="relevance", limit=1))
    assert page["total_estimate"] == 1
    assert page["items"][0]["title"] == TITLE
    assert page["next_cursor"] is None
    assert catalog.list(CatalogQuery.create(q=query, media="image"))["total_estimate"] == 0
    api = client.get("/api/catalog/items", query_string={"q": query, "media": "album"})
    assert api.status_code == 200 and api.json["total_estimate"] == 1


def test_mixed_search_keeps_only_matching_albums_and_standalone_results(albums):
    _app, client, _db, sync, catalog, _source, folders, items, *_ = albums
    folders["work"]["name"] = "Overlap album"
    for item in items:
        if item["id"] in {"page-1", "video", "loose", "child-page"}:
            item["name"] = f"Overlap {item['id']}"
    sync.sync(["eagle"])

    target = "/navigator/?q=overlap&source=eagle&limit=1&sort=title"
    titles = []
    while target:
        page = BeautifulSoup(client.get(target).data, "html.parser")
        assert page.select_one("#navigator-results-heading").text == "3 個項目"
        titles.extend(card.h3.text for card in page.select(".gallery-card"))
        next_link = page.select_one("[data-browse-next]")
        target = next_link["href"] if next_link else None
    assert titles == ["Overlap album", "Overlap child-page", "Overlap loose"]

    api = client.get("/api/catalog/items", query_string={"q": "overlap", "source": "eagle"})
    assert api.json["total_estimate"] == 3
    assert {item["title"] for item in api.json["items"]} == set(titles)
    query = CatalogQuery.create(q="overlap", sources=["eagle"])
    assert {catalog.get(item_id)["title"] for item_id in catalog.image_sequence(query)} == set(titles[1:])
    member_only = catalog.list(CatalogQuery.create(q="page-1", sources=["eagle"]))
    assert [item["title"] for item in member_only["items"]] == ["Overlap page-1"]
    videos = catalog.list(CatalogQuery.create(q="overlap", sources=["eagle"], channel="video"))
    assert [item["title"] for item in videos["items"]] == ["Overlap video"]


def test_album_card_opens_images_and_videos_without_outer_filters_and_returns_to_search(albums):
    _app, client, _db, _sync, catalog, _source, _folders, _items, signature, _calls = albums
    response = client.get("/navigator", query_string={"q": TITLE, "media": "album", "source": "eagle", "tags": "nature", "sort": "title", "view": "list"})
    assert response.status_code == 200
    soup = BeautifulSoup(response.data, "html.parser")
    assert len(soup.select('[data-navigator-item]')) == 1
    card = soup.select_one('[data-card-type="album"]')
    assert '成員包含：nature 1／101' in card.get_text(' ', strip=True)
    assert card.select_one('a[href^="/library/items/"]') is not None
    assert card.select_one('[data-gallery-detail-open]') is None
    assert ' '.join(card.select_one('.gallery-album-count').text.split()) == "圖集 · EAGLE · 100 張 · 無原站連結"
    target = card.select_one('.gallery-card-media')["href"]
    params = parse_qs(urlsplit(target).query)
    assert not {"q", "tags", "favorite", "cursor", "type"} & params.keys()
    assert "media" not in params and params["sort"] == ["page_order"]
    assert params["target"] == [f"eagle_folder:{signature}:work"]
    assert params["channel"] == ["album"] and params["album_reading"] == ["1"]
    seen = []
    while target:
        contents = client.get(target)
        assert contents.status_code == 200
        page = BeautifulSoup(contents.data, "html.parser")
        assert page.select_one('h1').get_text(strip=True) == TITLE
        search = page.select_one('form:has(#globalSearch)')
        assert not search.select_one('[name=q]').get('value')
        assert search.select_one('[name=channel]')['value'] == 'album'
        assert not search.select_one('[name=media]')
        assert not search.select_one('[name=tags], [name=album_reading], [name=target], [name=return_to], [name=cursor]')
        assert not page.select_one('#album-filter-query, .navigator-advanced')
        assert page.select_one('[data-album-return]') is not None
        seen.extend(item.select_one('h3').get_text(strip=True) for item in page.select('[data-navigator-item]'))
        next_link = page.select_one('.gallery-pagination a')
        target = next_link["href"] if next_link else None
    assert seen == [*[f"{number}.jpg" for number in range(1, 101)], "video"]
    back = client.get(page.select_one('[data-album-return]')["href"])
    assert len(BeautifulSoup(back.data, "html.parser").select('[data-card-type="album"]')) == 1


def test_rename_and_member_changes_keep_identity_and_refresh_derived_tags_cover_and_count(albums):
    _app, _client, _db, sync, catalog, _source, folders, items, _sig, _calls = albums
    original = album(catalog)
    catalog.record_event(original["id"], "favorite")
    folders["work"]["name"] = "更名作品"
    items[:] = [row for row in items if row["id"] not in {"page-1", "page-2"}]
    result = sync.sync(["eagle"])["eagle"]
    assert result["status"] == "complete", result
    updated = catalog.get(original["id"])
    assert updated["title"] == "更名作品" and updated["favorite"]
    assert updated["thumbnail_ref"].endswith("?page=3")
    assert "nature" not in updated["tags"]
    assert catalog.list(CatalogQuery.create(q=TITLE, media="album"))["total_estimate"] == 0
    assert catalog.list(CatalogQuery.create(q="更名", media="album"))["total_estimate"] == 1
    assert json.loads(updated["origins"][0]["metadata_json"])["image_count"] == 98


@pytest.mark.parametrize("full_rescan", [False, True], ids=["incremental", "full"])
def test_album_resync_preserves_manual_metadata_in_search_and_filters(albums, full_rescan):
    _app, client, db, sync, catalog, _source, folders, items, *_ = albums
    folders["work"]["description"] = "出演者：Original Person\n題材：Original Topic"
    page = next(row for row in items if row["id"] == "page-2")
    page.update(tags=["nature", "Saved Label"], modified_at="2")
    assert sync.sync(["eagle"])["eagle"]["status"] == "complete"
    original = album(catalog)
    assert original["classification"]["fields"]["people"]["values"] == ["Original Person"]
    assert original["classification"]["fields"]["topics"]["values"] == ["Original Topic"]
    book = original["id"]

    def get_soup(url, *, query_string=None):
        response = client.get(url, query_string=query_string)
        assert response.status_code == 200
        return BeautifulSoup(response.data, "html.parser")

    detail_url = f"/albums/{book}/?channel=album&source=eagle"
    form = get_soup(detail_url)
    assert not form.select_one("[data-album-editor]")
    response = client.post(detail_url, data={
        "csrf_token": form.select_one("[name=csrf_token]")["value"],
        "mode_people": "user", "value_people": "Saved Person",
        "mode_topics": "user", "value_topics": "Saved Topic",
        "personal_tags": "Saved Label",
    })
    assert response.status_code == 303

    browse_url = "/navigator/?channel=album&source=eagle"
    scope = {"channel": "album", "source": "eagle"}

    def assert_book(result):
        assert result.select_one("#navigator-results-heading").get_text(strip=True) == "1 本圖集"
        assert [card["data-navigator-item"] for card in result.select("[data-navigator-item]")] == [book]

    def assert_findable():
        browse = get_soup(browse_url)
        for row, label in (("people", "Saved Person"), ("tags", "Saved Label")):
            choice = browse.select_one(f'[data-explore-row="{row}"] [data-explore-choice="{label}"]')
            assert choice["data-explore-count"] == "1"
            assert_book(get_soup(choice["href"]))
        topic = browse.select_one('#navigator-field-topics option[value="topics=Saved Topic"]')
        assert topic is not None
        assert_book(get_soup("/navigator/", query_string={**scope, "attribute": topic["value"]}))
        for label in ("Saved Person", "Saved Label", "Saved Topic"):
            assert_book(get_soup("/navigator/", query_string={**scope, "q": label}))

    assert_findable()
    folders["work"].update(name="Renamed Album", description="出演者：Updated Person\n題材：Updated Topic")
    page.update(tags=["new-source-tag"], modified_at="3")
    result = sync.sync(["eagle"], full_rescan=full_rescan)["eagle"]
    assert result["status"] == "complete", result
    assert result["full_rescan"] is full_rescan

    updated = catalog.get(book)
    assert updated["title"] == "Renamed Album"
    classification = updated["classification"]
    for key, value in (("people", "Saved Person"), ("topics", "Saved Topic")):
        assert classification["fields"][key]["values"] == [value]
        assert classification["fields"][key]["user_override"]
    assert classification["user_tags"] == ["Saved Label"]
    with db.engine.connect() as conn:
        source_fields = dict(conn.execute(text("""SELECT field_key, json_extract(values_json,'$[0]')
            FROM catalog_field_values WHERE catalog_item_id=:id AND source LIKE 'eagle:folder:%'
            AND field_key IN ('people', 'topics')"""), {"id": book}).all())
        derived = conn.execute(text("""SELECT t.name FROM catalog_item_tags it
            JOIN catalog_tags t ON t.id=it.tag_id WHERE it.catalog_item_id=:id
            AND it.source='eagle_folder_member'"""), {"id": book}).scalars().all()
    assert source_fields == {"people": "Updated Person", "topics": "Updated Topic"}
    assert derived == ["new-source-tag"]
    assert_findable()


def test_incremental_sync_skips_unchanged_albums_and_cleanup_keeps_live_folders(albums, monkeypatch):
    _app, _client, _db, sync, catalog, _source, _folders, _items, _sig, _calls = albums
    original_upsert = sync._upsert
    upserts = []
    def record(conn, **values):
        upserts.append(values["source_key"])
        return original_upsert(conn, **values)
    monkeypatch.setattr(sync, "_upsert", record)
    result = sync.sync(["eagle"])["eagle"]
    assert result["status"] == "complete" and result["album_count"] == 2
    assert not upserts
    preview = EagleLibraryService(sync.database).preview_cleanup()
    assert preview["count"] == 0
    assert album(catalog)["title"] == TITLE


def test_deleted_or_empty_folders_disappear_and_cleanup_preserves_images(albums):
    _app, _client, db, sync, catalog, _source, folders, items, _sig, _calls = albums
    work_id = album(catalog)["id"]
    del folders["work"]
    result = sync.sync(["eagle"])["eagle"]
    assert result["status"] == "complete", result
    assert catalog.list(CatalogQuery.create(media="album", q=TITLE))["total_estimate"] == 0
    library = EagleLibraryService(db)
    preview = library.preview_cleanup()
    assert preview["count"] == 1
    cleanup = library.cleanup(preview["token"])
    assert cleanup["deleted_items"] == 1
    assert catalog.list(CatalogQuery.create(media="image"))["total_estimate"] == 102
    with pytest.raises(LookupError):
        catalog.get(work_id)


def test_interrupted_scan_does_not_remove_existing_albums(albums, monkeypatch):
    _app, _client, db, sync, catalog, _source, folders, _items, _sig, _calls = albums
    work_id = album(catalog)["id"]
    monkeypatch.setattr(eagle_sync, "EAGLE_SYNC_PAGE_SIZE", 50)
    real_page = eagle_sync.get_eagle_catalog_page
    def interrupted(offset=0, limit=50):
        if offset == 50:
            raise RuntimeError("Interrupted fixture")
        return real_page(offset=offset, limit=limit)
    monkeypatch.setattr(eagle_sync, "get_eagle_catalog_page", interrupted)
    folders["work"]["name"] = "稍後更新"
    assert sync.sync(["eagle"])["eagle"]["status"] == "failed"
    assert catalog.get(work_id)["title"] == TITLE
    monkeypatch.setattr(eagle_sync, "get_eagle_catalog_page", real_page)
    result = sync.sync(["eagle"])["eagle"]
    assert result["status"] == "complete" and result["resumed"]
    assert catalog.get(work_id)["title"] == "稍後更新"


def test_folder_change_during_scan_does_not_commit_album_updates(albums, monkeypatch):
    _app, _client, _db, sync, catalog, _source, folders, _items, _sig, _calls = albums
    real_page = eagle_sync.get_eagle_catalog_page
    def changed(**values):
        folders["work"]["name"] = "掃描中更名"
        return real_page(**values)
    monkeypatch.setattr(eagle_sync, "get_eagle_catalog_page", changed)
    assert sync.sync(["eagle"])["eagle"]["status"] == "failed"
    assert album(catalog)["title"] == TITLE


def test_albums_respect_sources_and_library_protection(albums):
    _app, client, _db, _sync, catalog, source, _folders, _items, _sig, _calls = albums
    page = client.get("/navigator/?media=album&source=local", follow_redirects=True)
    assert not BeautifulSoup(page.data, "html.parser").select('[data-card-type="album"]')
    source["identity"] = "foreign-library"
    assert not catalog.list(CatalogQuery.create(media="album"))["items"]


def test_moving_images_between_folders_refreshes_counts_and_removes_empty_albums(albums):
    _app, _client, _db, sync, catalog, _source, _folders, items, _sig, _calls = albums
    work_id = album(catalog)["id"]
    for row in items:
        if row["media_type"] == "image" and row["folders"] == ["work"]:
            row["folders"] = ["child"]
    result = sync.sync(["eagle"])["eagle"]
    assert result["status"] == "complete", result
    assert result["album_count"] == 1
    with pytest.raises(LookupError):
        catalog.get(work_id)
    remaining = catalog.list(CatalogQuery.create(media="album"))["items"]
    assert len(remaining) == 1 and remaining[0]["title"] == "另一章"
    origin = catalog.get(remaining[0]["id"])["origins"][0]
    assert json.loads(origin["metadata_json"])["image_count"] == 101
    assert catalog.list(CatalogQuery.create(media="image"))["total_estimate"] == 102


def test_full_rescan_repairs_album_search_documents(albums):
    _app, _client, db, sync, catalog, *_rest = albums
    work_id = album(catalog)["id"]
    with db.write_transaction() as conn:
        conn.execute(text("DELETE FROM catalog_fts WHERE catalog_item_id=:id"), {"id": work_id})
    result = sync.sync(["eagle"], full_rescan=True)["eagle"]
    assert result["status"] == "complete", result
    assert album(catalog)["id"] == work_id
    with db.engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM catalog_fts WHERE catalog_item_id=:id"), {"id": work_id}).scalar() == 1


def test_folder_snapshot_keeps_names_descriptions_and_parent_identity(monkeypatch):
    from src.file_handler import eagle_integration
    monkeypatch.setattr(eagle_integration, "_get_eagle_library_info", lambda: {
        "status": "success", "data": {"id": "tree", "folders": [{
            "id": "parent", "name": "分類", "children": [{"id": "work", "name": TITLE, "description": "說明"}],
        }]},
    })
    signature, folders = eagle_integration.get_eagle_catalog_folders(detailed=True)
    assert signature == hashlib.sha256(b"tree").hexdigest()
    assert folders["work"] == {"name": TITLE, "parent_id": "parent", "description": "說明"}
    assert eagle_integration.get_eagle_catalog_folders()[1]["work"] == TITLE


@pytest.mark.parametrize(('width', 'ui'), [(1280, 'baseline'), (1440, 'workbench')])
def test_eagle_folder_paths_always_open_source_folders(albums, monkeypatch, width, ui):
    playwright = pytest.importorskip('playwright.sync_api')
    app, client, db, sync, _catalog, _source, folders, items, signature, _calls = albums
    folders['videos']['name'] = folders['child']['name']
    next(item for item in items if item['id'] == 'video')['folders'] = ['child', 'videos']
    assert sync.sync(['eagle'])['eagle']['status'] == 'complete'
    reader = ReadingService(db)
    video_id = reader.for_origin('eagle', 'video')
    child_id = reader.for_origin('eagle', album_source_key(signature, 'child'))
    child_album_path = f'/albums/{child_id}/'

    def source_folder(folder_id, **_):
        return {'name': folders[folder_id]['name'], 'category': 'folder', 'path': f'/EAGLE_folder/{folder_id}/'}, []

    monkeypatch.setattr('src.flowinone.web.eagle.get_eagle_images_by_folderid', source_folder)
    monkeypatch.setattr('src.flowinone.web.eagle.get_subfolders_info', lambda _: [])
    monkeypatch.setattr('src.flowinone.web.eagle.get_eagle_video_details', lambda _: (
        {'name': 'video', 'category': 'eagle-video',
         'folders': [{'id': 'child'}, {'id': 'videos'}]},
        {'name': 'video', 'source_url': '/serve_video/clip.mp4'},
    ))
    legacy = client.get(f'/EAGLE_video/video/?mode=general&ui={ui}')
    assert legacy.status_code == 200
    legacy_paths = BeautifulSoup(legacy.data, 'html.parser').select('.eagle-folder-paths ol')
    assert [[a.get_text() for a in path.select('a')] for path in legacy_paths] == [
        ['Eagle', '分類', TITLE, '另一章'], ['Eagle', '另一章'],
    ]
    assert [urlsplit(a['href']).path for a in legacy_paths[0].select('a')] == [
        '/EAGLE_folders/', '/EAGLE_folder/parent/', '/EAGLE_folder/work/', '/EAGLE_folder/child/',
    ]

    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(channel='chrome')
            page = browser.new_page(viewport={'width': width, 'height': 900})
            base = f'http://127.0.0.1:{server.server_port}'
            watch = f'{base}/watch/{video_id}/?source=eagle&mode=general&ui={ui}'
            assert page.goto(watch).ok
            source = page.get_by_role('link', name='EAGLE 影片', exact=True)
            playwright.expect(source).to_be_visible()
            source.click()
            page.wait_for_url('**/EAGLE_video/video/**')
            page.get_by_role('link', name='前往影片播放頁').press('Enter')
            page.wait_for_url(f'**/watch/{video_id}/**')
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            page.locator(".video-metadata > summary").click()
            album_link = page.locator('.eagle-folder-paths [data-open-album]')
            playwright.expect(album_link).to_have_count(1)
            assert urlsplit(album_link.get_attribute('href')).path == child_album_path
            album_link.click()
            page.wait_for_url(f'**{child_album_path}**')
            page.locator('[data-album-return]').first.click()
            page.wait_for_url(f'**/watch/{video_id}/**')
            page.locator(".video-metadata > summary").click()
            paths = page.get_by_role('navigation', name='Eagle 資料夾路徑').locator('ol')
            assert paths.count() == 2
            first, second = (paths.nth(i).get_by_role('link') for i in range(2))
            assert first.all_text_contents() == ['Eagle', '分類', TITLE, '另一章']
            assert second.all_text_contents() == ['Eagle', '另一章']
            root = urlsplit(first.first.get_attribute('href'))
            assert root.path == '/EAGLE_folders/'
            assert parse_qs(root.query) == {'ui': [ui]}
            if review := os.environ.get('FLOWINONE_REVIEW_DIR'):
                paths.nth(1).scroll_into_view_if_needed()
                page.screenshot(path=str(Path(review) / f'eagle-video-paths-{width}.png'))

            first.nth(2).focus()
            page.keyboard.press('Tab')
            playwright.expect(first.last).to_be_focused()
            page.keyboard.press('Enter')
            page.wait_for_url('**/EAGLE_folder/child/**')
            playwright.expect(page.get_by_role('heading', name='另一章', exact=True)).to_be_visible()

            assert page.goto(f'{base}{child_album_path}?source=eagle&mode=general&ui={ui}').ok
            album_paths = page.get_by_role('navigation', name='Eagle 資料夾路徑')
            links = album_paths.get_by_role('link')
            assert links.all_text_contents() == ['Eagle', '分類', TITLE, '另一章']
            assert [urlsplit(href).path for href in links.evaluate_all('links => links.map(link => link.href)')] == [
                '/EAGLE_folders/', '/EAGLE_folder/parent/', '/EAGLE_folder/work/', '/EAGLE_folder/child/',
            ]
            if review:
                page.screenshot(path=str(Path(review) / f'eagle-album-paths-{width}.png'))
            album_paths.get_by_role('link', name=TITLE, exact=True).click()
            page.wait_for_url('**/EAGLE_folder/work/**')
            playwright.expect(page.get_by_role('heading', name=TITLE, exact=True)).to_be_visible()

            assert page.goto(watch).ok
            page.locator(".video-metadata > summary").click()
            second.last.click()
            page.wait_for_url('**/EAGLE_folder/videos/**')
            playwright.expect(page.get_by_role('heading', name='另一章', exact=True)).to_be_visible()
            playwright.expect(page.locator('.eagle-title [data-open-album]')).to_have_count(0)
            browser.close()
    finally:
        server.shutdown()
        thread.join()


def test_album_member_new_tab_link_preserves_the_album_and_outer_search(albums):
    _app, client, _db, _sync, _catalog, _source, _folders, _items, signature, _calls = albums
    outer = '/navigator/?media=album&q=forest&source=eagle&ui=workbench#item-album'
    from urllib.parse import urlencode
    album_url = '/navigator/?' + urlencode({
        'source': 'eagle', 'target': f'eagle_folder:{signature}:work',
        'sort': 'page_order', 'view': 'list', 'shape': 'portrait', 'names': 'hide',
        'return_to': outer, 'ui': 'workbench',
    })
    response = client.get(album_url)
    assert response.status_code == 200
    page = BeautifulSoup(response.data, 'html.parser')
    link = page.select_one('[data-navigator-item] .gallery-card-media')
    detail_query = parse_qs(urlsplit(link['href']).query)
    assert detail_query['return_to'] == [album_url]
    assert detail_query['ui'] == ['workbench']
    returned = parse_qs(urlsplit(detail_query['return_to'][0]).query)
    assert returned['target'] == [f'eagle_folder:{signature}:work']
    assert returned['sort'] == ['page_order']
    assert returned['view'] == ['list']
    assert returned['return_to'] == [outer]


def test_album_channel_opens_the_existing_reader_and_returns_to_its_cover(albums):
    _app, client, _db, _sync, _catalog, _source, _folders, _items, signature, _calls = albums
    root = '/navigator/?channel=album&source=eagle&q=' + TITLE + '&view=list&shape=portrait&names=hide'
    page = BeautifulSoup(client.get(root).data, 'html.parser')
    assert page.select_one('.nav-links [aria-current=page]').text == '漫畫／圖集'
    assert {card['data-media-category'] for card in page.select('.gallery-card')} == {'album'}
    folders_page = BeautifulSoup(client.get('/navigator/?channel=album&source=eagle').data, 'html.parser')
    for link in folders_page.select('.workbench-folder-link'):
        folder_page = BeautifulSoup(client.get(link['href']).data, 'html.parser')
        assert len(folder_page.select('.gallery-card')) == int(link.select_one('small').text)
        assert {card['data-media-category'] for card in folder_page.select('.gallery-card')} == {'album'}
    target = page.select_one('.gallery-card-media')['href']
    assert urlsplit(target).path.startswith('/albums/')
    values = parse_qs(urlsplit(target).query)
    assert values['channel'] == ['album'] and values['album_reading'] == ['1']
    assert values['target'] == [f'eagle_folder:{signature}:work']
    assert 'view' not in values and values['shape'] == ['portrait']
    assert 'q' not in values and 'tags' not in values
    seen = []
    while target:
        response = client.get(target)
        assert response.status_code == 200
        reader = BeautifulSoup(response.data, 'html.parser')
        assert urlsplit(target).path.startswith('/albums/')
        assert reader.select_one('main[data-page-family=album]')
        assert reader.select_one('[data-gallery-view=grid]')
        assert reader.select_one('button.gallery-card-media[data-gallery-image]')
        assert reader.select_one('.nav-links [aria-current=page]').text == '漫畫／圖集'
        assert reader.select_one('#globalSearch')['placeholder'] == '搜尋漫畫／圖集'
        assert not reader.select_one('.workbench-sidebar')
        assert not reader.select_one('#navigator-query')
        search = reader.select_one('form:has(#globalSearch)')
        assert search['action'] == '/navigator/'
        assert search.select_one('input[name=channel]')['value'] == 'album'
        assert not search.select_one('input[name=album_reading]')
        assert not reader.select_one('#album-filter-query, .navigator-advanced')
        assert reader.select_one('#navigator-sort-form input[name=album_reading]')['value'] == '1'
        seen.extend(card.select_one('h3').get_text(strip=True) for card in reader.select('.gallery-card'))
        link = reader.select_one('[data-browse-next]')
        target = link['href'] if link else None
    assert seen == [*[f'{number}.jpg' for number in range(1, 101)], 'video']
    back = reader.select_one('[data-album-return]')['href']
    assert parse_qs(urlsplit(back).query)['channel'] == ['album']
    assert len(BeautifulSoup(client.get(back).data, 'html.parser').select('.gallery-card')) == 1


def test_album_reader_search_sort_preview_and_saved_view_remain_inside_the_book(albums, monkeypatch):
    _app, client, db, sync, catalog, _source, _folders, items, signature, _calls = albums
    for item in items:
        if item['id'] in {'loose', 'page-1', 'page-2'}:
            item['tags'] = ['shared']
    sync.sync(['eagle'])
    query = CatalogQuery.create(channel='album', album_reading=True,
        target=f'eagle_folder:{signature}:work', sources=['eagle'], sort='page_order', limit=1)
    assert query.media == ''
    member = catalog.list(query)['items'][0]
    root = '/navigator/?' + urlencode({
        'channel': 'album', 'album_reading': '1', 'target': query.target, 'source': 'eagle',
        'sort': 'title', 'q': '1.jpg', 'return_to': '/navigator/?channel=album&source=eagle'})
    response = client.get(root)
    assert response.status_code == 200
    page = BeautifulSoup(response.data, 'html.parser')
    assert page.select('.gallery-card')
    assert {card['data-media-category'] for card in page.select('.gallery-card')} == {'image'}
    reset_url = page.select_one('.catalog-clear')['href']
    assert parse_qs(urlsplit(reset_url).query)['sort'] == ['page_order']
    reset = client.get(reset_url)
    reset_page = BeautifulSoup(reset.data, 'html.parser')
    assert reset_page.select_one('#navigator-results-heading').text == '101 個項目'
    assert reset_page.select_one('#navigator-sort option[selected]')['value'] == 'page_order'
    assert [card.select_one('h3').get_text(strip=True) for card in reset_page.select('.gallery-card')] == [
        f'{number}.jpg' for number in range(1, 49)
    ]
    values = {'channel': 'album', 'album_reading': '1', 'target': query.target, 'source': 'eagle'}
    preview = client.get(f'/api/catalog/items/{member["id"]}', query_string=values)
    assert preview.status_code == 200 and preview.json['item_type'] == 'image'
    for target in preview.json['browse_targets']:
        target_values = parse_qs(urlsplit(target['url']).query)
        assert target_values['channel'] == ['album'] and 'album_reading' not in target_values
        target_page = BeautifulSoup(client.get(target['url']).data, 'html.parser')
        assert {card['data-media-category'] for card in target_page.select('.gallery-card')} <= {'album'}
        if target['kind'] == 'eagle_folder':
            assert len(target_page.select('.gallery-card')) == 1
    related = client.get(f'/api/catalog/items/{member["id"]}/related', query_string=values).json['items']
    assert related and {item['id'] for item in related} <= catalog.matching_ids(query, [item['id'] for item in related])
    saved = client.post('/api/catalog/saved-searches', json={'label': '閱讀這本圖集', 'query': query.public_dict()})
    assert saved.status_code == 201 and saved.json['query']['album_reading'] is True
    saved_page = client.get(f'/navigator/views/{saved.json["id"]}/', follow_redirects=True)
    assert saved_page.status_code == 200
    assert BeautifulSoup(saved_page.data, 'html.parser').select_one('[data-card-type=image]')
    with db.engine.connect() as conn:
        loose = conn.execute(text("SELECT id FROM catalog_items WHERE identity_key='eagle:loose'")).scalar_one()
    assert client.get(f'/api/catalog/items/{loose}', query_string=values).status_code == 404
    assert client.get(f'/api/catalog/items/{member["id"]}?channel=album').status_code == 404
    monkeypatch.setattr('src.flowinone.web.eagle.get_eagle_image_details', lambda key: (
        {'name': '1.jpg', 'tags': ['shared']},
        {'name': '1.jpg', 'source_url': '/static/default_thumbnail.svg', 'thumbnail_route': '/static/default_thumbnail.svg'}))
    detail = client.get('/EAGLE_image/page-1/', query_string={'return_to': root})
    assert detail.status_code == 200
    detail_page = BeautifulSoup(detail.data, 'html.parser')
    assert detail_page.select_one('.nav-links [aria-current=page]').text == '漫畫／圖集'
    assert detail_page.select_one('#globalSearch')['placeholder'] == '搜尋漫畫／圖集'
    assert all(parse_qs(urlsplit(link['href']).query)['channel'] == ['album']
               for link in detail_page.select('.navigator-browse-group a'))


def test_album_reader_source_removal_and_invalid_reading_context_are_safe(albums):
    _app, client, _db, _sync, _catalog, _source, _folders, _items, signature, _calls = albums
    root = f'/navigator/?channel=album&album_reading=1&target=eagle_folder:{signature}:work'
    page = BeautifulSoup(client.get(root).data, 'html.parser')
    token = page.select_one('#global-source-form input[name=csrf_token]')['value']
    response = client.post('/browse-sources/', data={'csrf_token': token, 'source': 'local', 'return_to': root})
    values = parse_qs(urlsplit(response.location).query)
    assert response.status_code == 303 and values['channel'] == ['album']
    assert 'target' not in values and 'album_reading' not in values
    assert client.get(response.location).status_code == 200
    for values in ({'channel': 'album', 'album_reading': True},
                   {'channel': 'video', 'album_reading': True, 'target': f'eagle_folder:{signature}:work'}):
        with pytest.raises(ValueError):
            CatalogQuery.create(**values)


def test_management_album_shortcuts_respect_library_mode_and_visibility(albums):
    from src.flowinone.catalog.albums import folder_album_targets, visible_folder_albums

    _, _, db, _, catalog, source, *_ = albums
    work = album(catalog)['id']
    assert visible_folder_albums(db, ['work', 'empty'], 'general') == {'work': work}
    assert not visible_folder_albums(db, ['work'], 'nsfw')
    with db.engine.begin() as conn:
        conn.execute(text("UPDATE catalog_items SET browse_mode='nsfw' WHERE id=:id"), {'id': work})
    targets = folder_album_targets(db, ['work', 'child'])
    assert targets['work'] == (work, 'nsfw')
    assert targets['child'][1] == 'general'
    assert not visible_folder_albums(db, ['work'], 'general')
    catalog.record_event(work, 'hide')
    assert not visible_folder_albums(db, ['work'], 'nsfw')
    assert not folder_album_targets(db, ['work'])
    assert visible_folder_albums(db, ['child'], 'general')
    source['identity'] = 'different-library-with-identical-folder-ids'
    assert not visible_folder_albums(db, ['child'], 'general')


def test_downloaded_album_original_link_uses_only_a_known_work_page(albums):
    _, client, db, sync, catalog, _, _, items, *_ = albums
    book = album(catalog)['id']
    url = f'/albums/{book}/?mode=general&source=eagle'

    def original(suffix=''):
        response = client.get(url + suffix)
        assert response.status_code == 200
        links = BeautifulSoup(response.data, 'html.parser').select('.album-heading .media-origin')
        assert len(links) <= 1
        return links[0]['href'] if links else None

    assert original() is None
    pages = [item for item in items if 'work' in item['folders']]
    with db.write_transaction() as conn:
        conn.execute(text("UPDATE catalog_items SET original_url='javascript:void(0)' WHERE id=:id"), {'id': book})
        conn.execute(text("UPDATE catalog_origins SET original_url='https://publisher.test/' WHERE catalog_item_id=:id"),
                     {'id': book})
    assert original() is None
    for page in pages:
        page.update(original_url=f'https://cdn.test/{page["id"]}.jpg', modified_at='2')
    sync.sync(['eagle'])
    assert original() is None
    gallery = 'https://publisher.test/album/7?lang=zh&view=full'
    for page in pages:
        page.update(description=json.dumps({'metadata': {'galleryUrl': gallery}}), modified_at='3')
    sync.sync(['eagle'])
    assert original() == gallery
    assert original('&reader=1') == gallery
    pages[0].update(description=json.dumps({'source': 'https://publisher.test/album/8'}), modified_at='4')
    sync.sync(['eagle'])
    assert original() is None
    with db.write_transaction() as conn:
        conn.execute(text("UPDATE catalog_items SET original_url=:url WHERE id=:id"),
                     {'url': 'https://publisher.test/album/9', 'id': book})
    assert original() == 'https://publisher.test/album/9'


def test_album_photo_pages_require_one_work(albums):
    _, client, db, _, catalog, *_ = albums
    book = album(catalog)['id']
    api = f'/albums/{book}/original?mode=general'
    work = 'https://publisher.test/en/works/71'
    with db.engine.connect() as conn:
        ids = conn.execute(text('SELECT member_id FROM catalog_album_members WHERE album_id=:id LIMIT 2'),
                           {'id': book}).scalars().all()

    def update(first, second):
        with db.write_transaction() as conn:
            conn.execute(text('UPDATE catalog_origins SET original_url=:url WHERE catalog_item_id=:id'),
                         [{'url': url, 'id': key} for key, url in zip(ids, (first, second))])
        return client.get(api).json['url']

    assert update(work + '/photo/1', work + '/photo/2') == work
    listing = client.get('/navigator/?channel=album&mode=general&source=eagle')
    card = BeautifulSoup(listing.data, 'html.parser').select_one(f'#item-{book}')
    assert card.select_one('.album-source-link')['href'] == card.select_one('.gallery-card-open')['href'] == work
    assert update(work + '/photo/1', work + '/photo/2?other=1') is None
    assert update(work + '/photo/1', work.replace('71', '72') + '/photo/2') is None
    assert update(work + '/photo/1', work.replace('publisher', 'other') + '/photo/2') is None
    assert '無原站連結' in client.get(f'/albums/{book}/?mode=general&source=eagle').get_data(as_text=True)


def test_eagle_five_star_favorites_backfill_and_manual_removal(albums, monkeypatch):
    _app, client, db, sync, catalog, _source, _folders, items, *_ = albums
    by_key = {item["id"]: item for item in items}
    query = CatalogQuery.create(sources=["eagle"], favorite=True)

    def favorites():
        return {item["title"] for item in catalog.list(query)["items"]}

    # Existing manual choices, including an opt-out before the first import.
    loose = catalog.list(CatalogQuery.create(sources=["eagle"], q="loose"))["items"][0]
    catalog.record_event(loose["id"], "favorite")
    catalog.record_event(loose["id"], "unfavorite")
    for key in ("page-1", "video", "loose"):
        by_key[key]["star"] = 5
    by_key["page-2"]["star"] = 4
    # Legacy sync stored the ratings but never set favorites.
    with monkeypatch.context() as legacy:
        legacy.setattr(eagle_sync, "_import_five_star_favorites", lambda conn, now: 0)
        assert sync.sync(["eagle"])["eagle"]["status"] == "complete"
    assert not favorites()
    video = catalog.list(CatalogQuery.create(sources=["eagle"], media="video"))["items"][0]
    catalog.record_event(video["id"], "open")
    result = sync.sync(["eagle"])["eagle"]
    assert result["skipped"] == len(items)
    assert result["favorites_added"] == 2
    assert favorites() == {"1.jpg", "video"}
    assert not album(catalog)["favorite"]
    assert catalog.get(video["id"])["open_count"] == 1
    response = client.post(f"/api/catalog/items/{video['id']}/events", json={"event_type": "unfavorite"})
    assert response.status_code == 200
    for stars, full in ((5, False), (3, False), (5, False), (5, True)):
        by_key["video"]["star"] = by_key["page-1"]["star"] = stars
        assert sync.sync(["eagle"], full_rescan=full)["eagle"]["favorites_added"] == 0
        assert favorites() == {"1.jpg"}
    with db.engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM catalog_events WHERE event_type='favorite' "
                                 "AND json_extract(metadata_json,'$.source')='eagle_five_star'")).scalar() == 2


@pytest.mark.parametrize("width", [1280, 1440])
def test_five_star_image_removal_desktop(albums, width):
    from playwright.sync_api import expect, sync_playwright

    app, _client, _db, sync, _catalog, _source, _folders, items, *_ = albums
    items[0]["star"] = 5
    assert sync.sync(["eagle"])["eagle"]["favorites_added"] == 1
    server = make_server("127.0.0.1", 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(channel="chrome")
            page = browser.new_page(viewport={"width": width, "height": 900})
            url = f"http://127.0.0.1:{server.server_port}/navigator/?source=eagle&mode=general&media=image&favorite=1"
            assert page.goto(url).ok
            cards = page.locator(".gallery-card")
            expect(cards).to_have_count(1)
            cards.first.hover()
            with page.expect_response(lambda r: r.url.endswith("/events") and r.request.method == "POST") as event:
                cards.get_by_role("button", name="移出我的最愛：100.jpg").click(timeout=5000)
            assert event.value.ok
            assert sync.sync(["eagle"])["eagle"]["favorites_added"] == 0
            assert page.reload().ok
            expect(cards).to_have_count(0)
            browser.close()
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def test_eagle_visual_index_and_album_cover(albums, monkeypatch, tmp_path):
    from PIL import Image
    import numpy as np
    from src.flowinone.catalog import visual_index
    app, client, db, sync, catalog, source, folders, items, signature, _ = albums
    for n, key in enumerate(('PHOTO1', 'PHOTO2', 'PHOTO3')):
        items.append(dict(id=key, name=key + '.jpg', media_type='image', ext='jpg',
                          folders=['work'], tags=[], modified_at='1'))
        path = tmp_path / (key + '.info')
        path.mkdir()
        Image.new('RGB', (64, 64), (n*90, 0, 0)).save(path / 'original.jpg')
    assert sync.sync(['eagle'])['eagle']['status'] == 'complete'
    monkeypatch.setattr('src.flowinone.catalog.video_face_scan.indexed_root', lambda *args: (signature, tmp_path))
    def refresh():
        return visual_index.refresh(db, 'eagle', lambda images: np.eye(len(images), 512), lambda *_: None)
    assert refresh()['indexed'] == 3
    assert refresh()['skipped'] == 3
    book = album(catalog)['id']
    with db.engine.connect() as conn:
        ids = dict(conn.exec_driver_sql("SELECT source_key,catalog_item_id FROM catalog_origins WHERE source_key LIKE 'PHOTO%'").all())
    from src.flowinone.catalog.albums import set_album_cover
    set_album_cover(db, book, ids['PHOTO1'])
    url = f'/api/catalog/items/{book}/explore?kind=visual&source=eagle&mode=general'
    result = client.get(url).json
    assert result['selected'] == ids['PHOTO1']
    assert {i['id'] for i in result['items']} == {ids['PHOTO2'], ids['PHOTO3']}
    assert client.get(url + '&selected=' + ids['PHOTO2']).json['selected'] == ids['PHOTO2']
    assert client.get(url + '&selected=unknown').status_code == 404
    with db.write_transaction() as conn:
        conn.exec_driver_sql("UPDATE visual_index SET revision='stale' WHERE item_id=?", (ids['PHOTO2'],))
    assert [r['id'] for r in client.get(url).json['items']] == [ids['PHOTO3']]


def test_sync_indexes_new_face_pages_and_opens_reader(albums, monkeypatch, tmp_path):
    from io import BytesIO
    from PIL import Image
    import numpy as np
    from src.flowinone.catalog import face_index, face_jobs
    from src.flowinone.resource_library.worker import ResourceWorker

    app, client, db, sync, catalog, source, folders, items, signature, _ = albums
    scans = []
    jpeg = BytesIO()
    Image.new('RGB', (224,224), 'teal').save(jpeg, 'JPEG')

    def observe(model, row, frames, library):
        scans.append(row.source_key)
        if row.source_key not in ('page-90','NEWPHOTO'):
            return []
        vector = np.eye(1,512,dtype='<f4').tobytes()
        return [(row.source_key,row.id,vector,1,1,None,'[]',jpeg.getvalue())]

    monkeypatch.setattr('src.flowinone.catalog.video_face_scan.indexed_root', lambda *args: (signature,tmp_path))
    monkeypatch.setattr('src.flowinone.catalog.album_face_model.BuffaloFaceModels', lambda *a,**kw: object())
    monkeypatch.setattr(face_index,'observe',observe)
    monkeypatch.setattr(face_index,'timed_frames',lambda *a,**kw: [])
    monkeypatch.setattr(face_jobs.shutil,'which',lambda _: 'ffmpeg')
    with db.write_transaction() as conn:
        conn.exec_driver_sql("INSERT INTO face_auto_index VALUES (?,'general')",(signature,))
    worker = ResourceWorker(db)
    def update():
        assert sync.sync(['eagle'])['eagle']['status']=='complete'
        job, = worker.queue.list_active('catalog_face_index')
        claimed = next(j for j in worker._claim(100) if j['id']==job['id'])
        worker._process(claimed)
        result = worker.queue.get(job['id'])
        assert result['status']=='complete', result['error_message']

    update()
    assert 'page-90' in scans
    root = BeautifulSoup(client.get('/faces/?mode=general&source=eagle&minimum=1').data,'html.parser')
    url = root.select_one('.face-people a')['href']
    page = BeautifulSoup(client.get(url).data,'html.parser')
    link = page.select_one('.review-grid a')['href']
    assert 'resume_page=' in link
    reader = BeautifulSoup(client.get(link).data,'html.parser')
    assert reader.select_one('[data-single-album-reader]')
    assert urlsplit(reader.select_one('[data-work-face]')['href']).path == urlsplit(url).path
    assert json.loads(reader.select_one('[data-album-reader]')['data-album-reader'])['resume_page'] == parse_qs(urlsplit(link).query)['resume_page'][0]
    scans.clear()
    items.append(dict(id='NEWPHOTO',name='More.jpg',media_type='image',ext='jpg',
                      folders=['work'],tags=[],modified_at='1'))
    update()
    assert 'NEWPHOTO' in scans and 'page-90' not in scans
    page = BeautifulSoup(client.get(url).data,'html.parser')
    assert len(page.select('.review-grid article')) == 1
    assert page.find('a',string='照片 2')
