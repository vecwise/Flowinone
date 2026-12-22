"""Request-scoped source selection for browsing."""

from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from src.flowinone.web.browse_urls import safe_browse_return
from flask import Blueprint, abort, redirect, request, url_for

from src.flowinone.catalog.query import CATALOG_SOURCES

SOURCE_OPTIONS = (
    ("bookmarks", "書籤"), ("eagle", "Eagle"),
    ("local", "本機"), ("resources", "新增網址"),
)
bp = Blueprint("browse_sources", __name__)
DETAIL_ENDPOINTS = {
    "catalog.album_page", "catalog.video_watch", "catalog.image_reader", "media.view_image", "media.view_video",
    "eagle.view_eagle_image", "eagle.view_eagle_video", "resource_library.resource_detail",
    "resource_library.resource_versions",
}


def explicit_sources(params=None) -> tuple[str, ...]:
    params = request.args if params is None else params
    selected = params.getlist("source" if "source" in params else "sources")
    return tuple(source for source in CATALOG_SOURCES if source in selected)


def current_sources() -> tuple[str, ...]:
    if request.endpoint == "catalog.navigator_page":
        if request.args.get("type") == "bookmark":
            return ("bookmarks",)
        allowed = CATALOG_SOURCES[:-1] if request.args.get("scope") == "gallery" else CATALOG_SOURCES
        return tuple(source for source in explicit_sources() if source in allowed) or allowed
    return explicit_sources() or CATALOG_SOURCES


def with_sources(value: str, sources: tuple[str, ...]) -> str:
    if not value or not sources:
        return value
    target = urlsplit(value)
    pairs = [(key, item) for key, item in parse_qsl(target.query, keep_blank_values=True)
             if key not in {"source", "sources"}]
    pairs.extend(("source", source) for source in sources)
    return urlunsplit(target._replace(query=urlencode(pairs)))


def source_return_url(value: str, sources: tuple[str, ...]) -> str:
    """Retain only registered local HTML destinations; invalidate old paging."""
    from .ui_variants import is_ui_url

    if not is_ui_url(value):
        value = url_for("catalog.navigator_page")
    target = urlsplit(value)
    if target.path.startswith(('/albums/', '/watch/', '/video/', '/EAGLE_video/')):
        channel = 'album' if target.path.startswith('/albums/') else 'video'
        from .browse_modes import mode_for_url
        back = dict(parse_qsl(target.query)).get('return_to')
        target = urlsplit(safe_browse_return(back) or '')
        if target.path != '/navigator/':
            target = urlsplit(url_for('catalog.navigator_page', channel=channel, mode=mode_for_url(value)))
    reset = {"cursor", "offset", "resume_scroll"}
    if target.path.startswith('/directory/'):
        reset.add('page')
    if target.path.startswith('/home/'):
        reset.update({"batch", "page", "home_resume"})
    pairs = [(key, item) for key, item in parse_qsl(target.query, keep_blank_values=True) if key not in reset]
    target = target._replace(query=urlencode(pairs), fragment='' if target.path.startswith('/home/') else target.fragment)
    if target.path.rstrip("/") == "/navigator":
        pairs = [(key, item) for key, item in pairs
                 if key not in {"source", "sources", "scope", "context"}
                 and not (key == "type" and item == "bookmark")]
        pairs.append(("scope", "all"))
        target = target._replace(query=urlencode(pairs), fragment="")
        # A folder from a deselected source cannot remain the active set.
        values = dict(pairs)
        folder_target = values.get('target', '')
        removed = (((values.get('folder') or values.get('bookmark_group')) and 'bookmarks' not in sources)
                   or (folder_target.startswith(('eagle_tree:', 'eagle_folder:')) and 'eagle' not in sources)
                   or (folder_target.startswith('local_folder:') and 'local' not in sources))
        if removed:
            pairs = [(key, item) for key,item in pairs if key not in {'folder','bookmark_group','target','album_reading'}]
            pairs.append(('folder_reset','1'))
            target = target._replace(query=urlencode(pairs))
    return with_sources(urlunsplit(target._replace(scheme="", netloc="")), sources)


@bp.post("/browse-sources/")
def update_sources():
    requested = request.form.getlist("source")
    action = request.form.get("source_action")
    if action == "all":
        requested = CATALOG_SOURCES
    elif action == "add_bookmarks":
        requested = [*requested, "bookmarks"]
    if any(source not in CATALOG_SOURCES for source in requested):
        abort(400, description="不支援的瀏覽來源。")
    sources = tuple(source for source in CATALOG_SOURCES if source in requested)
    if not sources:
        abort(400, description="至少保留一個瀏覽來源。")
    return redirect(source_return_url(request.form.get("return_to", ""), sources), code=303)


def register_browse_sources(app):
    app.register_blueprint(bp)

    @app.context_processor
    def browse_source_context():
        from .browse_channels import current_channel
        from src.flowinone.catalog.channels import CHANNEL_LABELS, MEDIA_CHANNELS
        channel, sources = current_channel(), current_sources()
        if request.endpoint in DETAIL_ENDPOINTS:
            from .detail_recommendations import detail_query
            sources = detail_query().sources
        return {"browse_source_options": SOURCE_OPTIONS, "browse_selected_sources": sources,
                "browse_explicit_sources": explicit_sources(),
                "browse_channel": channel, "browse_channel_label": CHANNEL_LABELS.get(channel, ''),
                "browse_channels": CHANNEL_LABELS, "browse_media_channels": MEDIA_CHANNELS}
