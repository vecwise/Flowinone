import json
from pathlib import Path

from flask import Flask

import routes
from src.file_handler import chrome_bookmarks, media_cache
from src.file_handler.thumbnails.store import ThumbnailStore
from src.flowinone.web import chrome as chrome_routes
from src.flowinone.web import common as web_common


def test_chrome_page_never_fetches_remote_http(monkeypatch, tmp_path):
    bookmarks_path = tmp_path / "Bookmarks"
    bookmarks_path.write_text(
        json.dumps({
            "roots": {
                "synced": {
                    "id": "3",
                    "name": "Mobile Bookmarks",
                    "type": "folder",
                    "children": [],
                },
                "bookmark_bar": {
                    "id": "1",
                    "name": "Bookmarks bar",
                    "type": "folder",
                    "children": [{
                        "id": "2",
                        "name": "A public article",
                        "type": "url",
                        "url": "https://example.com/article",
                    }],
                }
            }
        }),
        encoding="utf-8",
    )
    store = ThumbnailStore(str(tmp_path / "cache.db"), str(tmp_path / "thumbs"))

    monkeypatch.setattr(chrome_bookmarks, "CHROME_BOOKMARK_PATH", str(bookmarks_path))
    monkeypatch.setattr(media_cache, "get_thumbnail_store", lambda: store)
    monkeypatch.setattr(chrome_routes, "get_thumbnail_store", lambda: store)
    monkeypatch.setattr(web_common, "compute_feature_flags", lambda: {
        "eagle": False,
        "chrome": True,
        "youtube": True,
        "db": False,
    })

    def fail_network(*args, **kwargs):
        raise AssertionError("Chrome request path attempted remote HTTP")

    monkeypatch.setattr("requests.sessions.Session.get", fail_network)
    monkeypatch.setattr("requests.get", fail_network)

    app = Flask(
        __name__, template_folder=str(Path(__file__).resolve().parents[1] / "templates")
    )
    app.config.update(TESTING=True, FLOWINONE_RESOURCE_DB_PATH=str(tmp_path / "catalog.db"))
    routes.register_routes(app)

    # The public entry must land on the bookmark bar even when another root comes first.
    response = app.test_client().get("/chrome/", follow_redirects=True)
    assert response.status_code == 200
    assert response.request.path == "/chrome/bookmark_bar/"
    assert b"A public article" in response.data
    assert b"data-thumbnail-id" in response.data
