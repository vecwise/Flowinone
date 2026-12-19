"""Standalone readers and Navigator previews share filtering, reasons and return context."""

from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

from bs4 import BeautifulSoup
import pytest

from run import create_app
from src.flowinone.catalog.browse import CatalogService
from src.flowinone.catalog.discovery import DiscoveryService
from src.flowinone.catalog.sync import CatalogSyncService
from src.flowinone.resource_library.database import get_resource_database
from src.flowinone.resource_library.service import ResourceService


@pytest.fixture
def readers(tmp_path, monkeypatch, automatic_eagle, automatic_local):
    monkeypatch.setattr("src.flowinone.web.common.compute_feature_flags", lambda: {
        "eagle": True, "chrome": False, "youtube": False, "db": True,
    })
    monkeypatch.setattr(CatalogService, "_eagle_allowed", lambda self: True)
    app = create_app({"TESTING": True, "FLOWINONE_CATALOG_SYNC_INLINE": False,
                      "FLOWINONE_RESOURCE_DB_PATH": str(tmp_path / "details.db"),
                      "FLOWINONE_RESOURCE_LINK_THUMBNAILS": False})
    db = get_resource_database(Path(app.config["FLOWINONE_RESOURCE_DB_PATH"]), migrate=True)
    resource = ResourceService(db, link_thumbnail_cache=False).create_url(
        "https://example.test/anchor", title="Design anchor", enqueue=False,
    )["resource"]
    resource["detail_url"] = f"/resources/{resource['id']}/"
    sync = CatalogSyncService(db)
    anchor_identity = sync._url_identity(resource["canonical_url"])[0]
    catalog = CatalogService(db)
    ids = {}
    with db.engine.begin() as conn:
        for source, key, path in (("local", "anchor.jpg", "anchor.jpg"),
                                  ("local", "anchor.mp4", "anchor.mp4"),
                                  ("eagle", "anchor", None)):
            anchor = sync._upsert(conn, identity_key=anchor_identity, source_kind=source, source_key=key,
                                 source_path=path, title="Design anchor", item_type="image",
                                 tags=(("design", "source"),), detail_uri="/image/anchor.jpg")
        rows = [
            ("local-match", "local", {}), ("eagle-match", "eagle", {}), ("resource-match", "resources", {}),
            ("wrong-tag", "local", {"tags": (("other", "source"),)}),
            ("wrong-title", "local", {"title": "Nature"}),
            ("wrong-type", "local", {"item_type": "video"}),
            ("wrong-duration", "local", {"duration_seconds": 500}),
            ("wrong-date", "local", {"captured_at": "2020-01-01"}),
            ("seen", "local", {}), ("not-favorite", "local", {}), ("hidden", "local", {}),
        ]
        for key, source, changes in rows:
            values = dict(identity_key=key, source_kind=source, source_key=key,
                          source_path=f"{key}.jpg" if source == "local" else None,
                          item_type="image", title=f"Reference design {key}",
                          detail_uri=f"/image/{key}.jpg" if source == "local" else
                                     f"/EAGLE_image/{key}/" if source == "eagle" else f"/resources/{key}/",
                          tags=(("design", "source"),), duration_seconds=60, captured_at="2026-09-01")
            values.update(changes)
            ids[key] = sync._upsert(conn, **values)
    for name, item_id in ids.items():
        if name != "not-favorite":
            catalog.record_event(item_id, "favorite")
    catalog.record_event(ids["seen"], "view")
    catalog.record_event(ids["hidden"], "hide")

    def loader(*args):
        return ({"name": "Design anchor", "category": "image", "tags": ["design"],
                 "folders": [{"name": "Design", "url": "/both/Design/"}],
                 "similar": [{"id": "bypass", "name": "Do not bypass filters", "media_type": "image"}]},
                {"name": "Design anchor", "relative_path": args[0], "source_url": "/static/default_thumbnail.svg",
                 "thumbnail_route": "/static/default_thumbnail.svg", "parent_url": "/both/Design/",
                 "mime_type": "video/mp4"})
    for module, functions in (("media", ("get_image_details", "get_video_details")),
                              ("eagle", ("get_eagle_image_details", "get_eagle_video_details"))):
        for function in functions:
            monkeypatch.setattr(f"src.flowinone.web.{module}.{function}", loader)
    filters = [("q", "Reference"), ("tags", "design"), ("type", "image"), ("favorite", "1"),
               ("unviewed", "1"), ("duration_min", "20"), ("duration_max", "120"),
               ("added_from", "2026-01-01"), ("added_to", "2026-12-31")]
    return app.test_client(), db, anchor, resource, ids, filters


def recommendations(page):
    soup = BeautifulSoup(page.data, "html.parser")
    return soup, {card["data-related-item"]: card for card in soup.select("[data-related-item]")}


@pytest.mark.parametrize("path", ["/image/anchor.jpg", "/EAGLE_image/anchor/", "resource"])
@pytest.mark.parametrize("rebuilt", [False, True])
def test_all_readers_match_preview_candidates_and_reasons(readers, path, rebuilt):
    client, db, anchor, resource, ids, filters = readers
    if rebuilt:
        DiscoveryService(db).rebuild_item_relations()
    if path == "resource":
        path = resource["detail_url"]
    root = "/navigator/?" + urlencode(filters + [("source", "local"), ("source", "eagle"), ("source", "resources")])
    response = client.get(path, query_string={"return_to": root})
    assert response.status_code == 200
    soup, cards = recommendations(response)
    expected = client.get(f"/api/catalog/items/{anchor}/related", query_string=filters).json["items"]
    assert set(cards) == {ids[name] for name in ("local-match", "eagle-match", "resource-match")}
    assert set(cards) == {item["id"] for item in expected}
    for item in expected:
        assert cards[item["id"]].select_one("[data-recommendation-reason]").get_text() == item["recommendation_reason"]
        assert item["recommendation_reason"] == "共同標籤：design"
        assert parse_qs(urlsplit(cards[item["id"]]["href"]).query)["return_to"] == [root]
    assert "Do not bypass filters" not in soup.get_text()


def test_return_url_sources_and_named_target_constrain_every_detail(readers):
    client, db, anchor, resource, ids, filters = readers
    root = "/navigator/?" + urlencode(filters + [("source", "eagle")])
    for path in ("/image/anchor.jpg", resource["detail_url"]):
        soup, cards = recommendations(client.get(path, query_string={"return_to": root}))
        assert set(cards) == {ids["eagle-match"]}
        assert [node["value"] for node in soup.select('.search-container [name=source]')] == ["eagle"]
    with db.engine.connect() as conn:
        from sqlalchemy import text
        tag_id = conn.execute(text("SELECT id FROM catalog_tags WHERE normalized_name='other'")).scalar_one()
    root = "/navigator/?target=tag:" + tag_id
    _, cards = recommendations(client.get("/image/anchor.jpg", query_string={"return_to": root}))
    # No shared tag with this target: do not fill the gap with unfiltered source suggestions.
    assert not cards


def test_title_only_relation_has_the_same_readable_reason_in_api_and_reader(readers):
    client, db, anchor, _, _, _ = readers
    with db.engine.begin() as conn:
        word_match = CatalogSyncService(db)._upsert(
            conn, identity_key="word-match", source_kind="local", source_key="word-match",
            item_type="image", title="Design anchor poster", detail_uri="/image/word-match.jpg",
        )
    DiscoveryService(db).rebuild_item_relations()
    api_items = client.get(f"/api/catalog/items/{anchor}/related?source=local").json["items"]
    reason = next(item["recommendation_reason"] for item in api_items if item["id"] == word_match)
    _, cards = recommendations(client.get("/image/anchor.jpg", query_string={"return_to": "/navigator/?source=local"}))
    assert cards[word_match].select_one("[data-recommendation-reason]").get_text() == reason
    assert reason.startswith("標題線索：")
    assert "word:" not in reason and "metadata_similar" not in reason


def test_recommendation_chain_retains_original_query_without_nesting(readers):
    client, _, _, _, ids, filters = readers
    root = "/navigator/?" + urlencode(filters + [("source", "local"), ("view", "list")])
    _, first = recommendations(client.get("/image/anchor.jpg", query_string={"return_to": root}))
    next_url = first[ids["local-match"]]["href"]
    response = client.get(next_url)
    assert response.status_code == 200
    soup, _ = recommendations(response)
    assert soup.find("a", href=root)
    assert parse_qs(urlsplit(next_url).query)["return_to"] == [root]


@pytest.mark.parametrize("kind", ["image", "video"])
def test_media_reader_places_one_subject_before_metadata_and_recommendations(readers, kind):
    client, _, _, _, _, _ = readers
    page = client.get("/image/anchor.jpg" if kind == "image" else "/video/anchor.mp4")
    soup, _ = recommendations(page)
    assert len(soup.select(".media-reading-stage img, .media-reading-stage video")) == 1
    assert len(soup.select("main h1")) == 1
    assert soup.select_one(".side-rail") is None
    if kind == "video":
        assert soup.select_one(".video-reading-tags a")
        assert soup.select_one('.media-reading-stage ~ .video-reading-header + .media-reading-info')
        assert "播放後會自動保存時間" not in soup.get_text()
    else:
        assert soup.select_one(".media-reading-group a")
    assert page.data.index(b'media-reading-stage') < page.data.index(b'media-reading-info') < page.data.index(b'id="related"')
    assert soup.select_one("video[autoplay]") is None


@pytest.mark.parametrize("return_to", ["https://example.com/navigator/?q=private", "//example.com/navigator/", "/api/catalog/items"])
def test_untrusted_return_urls_are_not_propagated(readers, return_to):
    client, _, _, _, _, _ = readers
    soup, cards = recommendations(client.get("/image/anchor.jpg", query_string={"return_to": return_to}))
    assert soup.find("a", href=return_to) is None
    assert all("return_to" not in parse_qs(urlsplit(card["href"]).query) for card in cards.values())


@pytest.mark.parametrize('rebuilt', [False, True])
def test_detail_recommendations_keep_every_classification_filter(readers, rebuilt):
    from src.flowinone.catalog.classification import ClassificationService
    client, db, anchor, resource, ids, filters = readers
    classification = ClassificationService(db)
    classification.update(ids['local-match'], {'browse_mode': ['General'], 'country': ['日本'], 'censorship': ['無碼']})
    classification.update(ids['eagle-match'], {'browse_mode': ['General'], 'country': ['日本'], 'censorship': ['有碼']})
    classification.update(ids['resource-match'], {'browse_mode': ['General'], 'country': ['美國'], 'censorship': ['無碼']})
    if rebuilt:
        DiscoveryService(db).rebuild_item_relations()
    selected = filters + [('attribute', 'country=日本'), ('attribute', 'censorship=無碼')]
    root = '/navigator/?' + urlencode(selected)
    for path in ('/image/anchor.jpg', resource['detail_url']):
        response = client.get(path, query_string={'return_to': root})
        assert response.status_code == 200
        _, cards = recommendations(response)
        assert set(cards) == {ids['local-match']}
        preview = client.get(f'/api/catalog/items/{anchor}/related', query_string=selected)
        assert set(cards) == {item['id'] for item in preview.json['items']}
