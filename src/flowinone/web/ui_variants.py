"""Preserve legacy presentation parameters on local page URLs only."""

from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from flask import current_app, request, url_for
from werkzeug.exceptions import HTTPException


# Old bookmarks may include these keys. Neither selects a different layout.
UI_KEYS = frozenset(('baseline', 'workbench'))
# Only HTML pages and their legacy redirects participate. Never decorate assets or APIs.
UI_ENDPOINTS = frozenset({
    "local.index", "local.content_library", "local.source_management", "local.collection_overview", "local.inventory_detail", "local.route_guide",
    "local.view_source_folders", "local.view_both", "local.view_grid", "local.view_slide",
    "local.view_item_db", "media.view_image", "media.view_video",
    "chrome.view_chrome_root", "chrome.view_chrome_folder", "chrome.view_chrome_youtube",
    "catalog.navigator_page", "catalog.navigator_saved_view", "catalog.duplicate_review_page",
    "catalog.collection_home", "catalog.collection_entry", "catalog.collection_directory",
    "catalog.directory_page", "catalog.directory_edit",
    "catalog.home_collection_settings", "catalog.home_collection_options",
    "catalog.reading_resume", "catalog.album_page", "catalog.video_watch", "catalog.image_reader",
    "catalog.classification_settings",
    "catalog.preference_settings",
    "catalog.media_review", "catalog.album_credit_review", "catalog.series_preview",
    "catalog.navigation_settings", "catalog.mode_settings", "catalog.collection_settings", "catalog.collection_editor", "catalog.topic_collection_members",
    "resource_library.resource_index", "resource_library.resource_detail", "resource_library.resource_versions",
    "eagle.list_all_eagle_folder", "eagle.view_eagle_folder", "eagle.list_eagle_tags",
    "eagle.view_images_by_tag", "eagle.list_eagle_smart_folders", "eagle.view_eagle_smart_folder",
    "eagle.eagle_stream", "eagle.search_eagle", "eagle.view_eagle_image", "eagle.view_eagle_video",
})


def current_ui():
    value = request.args.get("ui", request.form.get("ui", "baseline"))
    return value if value in UI_KEYS else "baseline"


def is_ui_url(value):
    """Accept only a same-origin, registered HTML page URL."""
    if not value or str(value).startswith(("#", "//")) or "\\" in str(value):
        return False
    try:
        target = urlsplit(str(value))
    except ValueError:
        return False
    if target.scheme and (target.scheme != request.scheme or not target.netloc):
        return False
    if target.netloc and target.netloc != request.host:
        return False
    try:
        endpoint, _ = current_app.url_map.bind_to_environ(request.environ).match(target.path, method="GET")
    except HTTPException:
        return False
    return endpoint in UI_ENDPOINTS


def ui_href(value, variant=None):
    """Keep all query pairs, nested return paths and anchors in legacy links."""
    if not is_ui_url(value):
        return value
    if variant is None and "ui" not in request.values:
        return value  # Baseline URLs retain their existing shape.
    selected = variant if variant in UI_KEYS else current_ui()
    target = urlsplit(str(value))
    pairs = [(key, item) for key, item in parse_qsl(target.query, keep_blank_values=True) if key != "ui"]
    pairs = [(key, ui_href(item, selected) if key == "return_to" else item) for key, item in pairs]
    pairs.append(("ui", selected))
    return urlunsplit(target._replace(query=urlencode(pairs)))


def register_ui_variants(app):
    app.jinja_env.filters["ui_href"] = ui_href

    @app.context_processor
    def ui_context():
        def presentation_url_for(endpoint, **values):
            return ui_href(url_for(endpoint, **values))

        return {"ui_key": current_ui(),
                "url_for": presentation_url_for}

    @app.after_request
    def preserve_ui_redirect(response):
        if 300 <= response.status_code < 400 and "Location" in response.headers and "ui" in request.values and not request.path.startswith("/api/"):
            response.headers["Location"] = ui_href(response.headers["Location"])
        return response
