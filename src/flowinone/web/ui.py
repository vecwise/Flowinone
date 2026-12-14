"""Presentation adapters for shared page families; source loaders keep ownership of data."""

from pathlib import Path
from urllib.parse import parse_qs, parse_qsl, unquote, urlencode, urlsplit, urlunsplit

from flask import render_template, request, url_for

from .common import get_feature_flags
from .browse_sources import source_preference
from src.flowinone.catalog.media import media_category

ITEM_TYPE_LABELS = {
    "image": "圖片", "video": "影片", "bookmark": "書籤", "folder": "資料夾", "album": "漫畫／圖集",
    "tag": "標籤", "article": "文章", "web_page": "網頁", "pdf": "PDF",
    "github": "GitHub", "social_post": "社群貼文", "file": "檔案", "unknown": "其他",
}
SOURCE_LABELS = {"local": "本機", "eagle": "Eagle", "chrome": "Chrome 書籤"}


def browse_view(*, allow_masonry: bool = False) -> str:
    view = request.args.get("view")
    if view in {"list", "continuous", "knowledge", "reader", "single", "linear"}:
        return "list"
    if allow_masonry and view == "masonry":
        return "masonry"
    return "grid"


def source_cards(data: list[dict], source: str) -> list[dict]:
    """Translate direct-source records to the same card contract as Catalog results."""
    cards = []
    for index, item in enumerate(data):
        kind = item.get("media_type", "image")
        uri = item.get("url") or item.get("detail_url") or "#"
        if kind in {"image", "video"} and uri.startswith("/") and not uri.startswith("//"):
            target = urlsplit(uri)
            pairs = [(key, value) for key, value in parse_qsl(target.query) if key != "return_to"]
            pairs.append(("return_to", request.full_path.rstrip("?")))
            uri = urlunsplit(("", "", target.path, urlencode(pairs), target.fragment))
        try:
            domain = urlsplit(uri).hostname or ""
        except ValueError:
            domain = ""
        path = item.get("path_display") or " / ".join(item.get("folder_labels") or [])
        cards.append({
            "id": item.get("id") or str(index), "catalog_item": False,
            "title": item.get("name") or item.get("title") or "未命名",
            "item_type": kind, "launch_uri": uri,
            "media_category": media_category(kind, uri),
            "launch_source": "bookmarks" if source == "chrome" else source,
            "launch_source_label": SOURCE_LABELS.get(source, source),
            "target_blank": kind == "bookmark", "thumbnail_ref": item.get("thumbnail_route"),
            "thumbnail_is_fallback": False, "site_domain": domain, "site_mark": domain[:2].upper(),
            "card_description": item.get("description"),
            "card_tags": (item.get("tags") or [])[:4], "collection_path": path,
            "collection_label": path.rsplit(" / ", 1)[-1] if path else "",
            "thumbnail_id": item.get("id") if kind == "bookmark" else None,
            "thumbnail_status": item.get("thumbnail_status"), "sources": [],
            "thumbnail_provider": item.get("thumbnail_provider"),
            "media_uri": source_media_uri(uri, source, kind),
            "media_width": item.get("width") or 0, "media_height": item.get("height") or 0,
        })
    return cards


def source_media_uri(uri, source, kind):
    if source not in {"local", "eagle"} or kind not in {"image", "video"}:
        return None
    parsed = urlsplit(uri)
    prefix = f"/EAGLE_{kind}/" if source == "eagle" else f"/{kind}/"
    if parsed.scheme or parsed.netloc or not parsed.path.startswith(prefix):
        return None
    key = unquote(parsed.path[len(prefix):].rstrip("/"))
    return url_for("media.browse_media_content", source=source, media_kind=kind, key=key,
                   src=parse_qs(parsed.query).get("src", ["external"])[0] if source == "local" else None)


def _apply_local_folder_covers(database, records, mode):
    from src.file_handler.item_db import fetch_folder_covers
    from src.flowinone import config
    from src.flowinone.catalog.source_records import filter_source_records

    src = "external" if request.args.get("src", "external") == "external" else "internal"
    base_dir = config.DB_route_external if src == "external" else config.DB_route_internal
    if not base_dir:
        return
    root = Path(base_dir).absolute()
    folders = {}
    for record in records:
        if record.get("media_type") == "folder" and record.get("item_path"):
            path = Path(record["item_path"])
            if path.is_relative_to(root) and path != root:
                folders[path.relative_to(root).as_posix()] = record
    candidates = fetch_folder_covers(str(root), folders, src)
    for cover in filter_source_records(database, candidates, "local", mode):
        folder = folders.pop(cover["cover_for"], None)
        if folder is not None:
            folder["thumbnail_route"] = cover["thumbnail_route"]


def render_source_browse(*, metadata: dict, data: list[dict]):
    from .database import request_database
    from .browse_sources import current_sources
    from src.flowinone.catalog.query import CatalogQuery
    from src.flowinone.catalog.browse import CatalogService
    from src.flowinone.catalog.workbench import sidebar_context
    source = request.blueprint or "local"
    from .browse_modes import current_mode
    from src.flowinone.catalog.source_records import filter_source_records
    original_count = len(data)
    source_kind = 'bookmarks' if source == 'chrome' else source
    preferred = source_preference()
    excluded = bool(preferred and source_kind not in preferred)
    database = request_database()
    mode = current_mode()
    data = [] if excluded else filter_source_records(database, data, source_kind, mode)
    if data and source == "local":
        _apply_local_folder_covers(database, data, mode)
    if data and source == 'eagle':
        from src.flowinone.catalog.eagle_folder_covers import eagle_folder_covers, eagle_smart_folder_covers

        folders = {record['id']: record for record in data if record.get('media_type') == 'folder' and record.get('id')}
        covers = (eagle_smart_folder_covers(database, folders.values(), mode) if metadata.get('category') == 'smart-collections'
                  else eagle_folder_covers(database, folders.keys(), mode))
        for folder_id, cover in covers.items():
            folders[folder_id]['thumbnail_route'] = cover
    filtered = len(data) != original_count
    cards = source_cards(data, source)
    categories = {item["media_category"] for item in cards}
    media_scope = next(iter(categories)) if len(categories) == 1 and not any(item["item_type"] in {"folder", "tag"} for item in cards) else ""
    pagination = metadata.get("pagination") or {}
    current_batch = filtered or bool(pagination)
    links = [{"label": "返回收藏", "url": url_for("catalog.navigator_page", scope="all")}]
    if source == "eagle" and get_feature_flags().get("eagle"):
        links.extend({"label": label, "url": url_for(endpoint)} for label, endpoint in (
            ("資料夾", "eagle.list_all_eagle_folder"), ("標籤", "eagle.list_eagle_tags"),
            ("智慧資料夾", "eagle.list_eagle_smart_folders"), ("串流", "eagle.eagle_stream"),
        ))
    return render_template(
        "browse.html", title=metadata.get("name", "來源瀏覽"), metadata=metadata,
        browse={"kind": "source", "heading": metadata.get("name", "來源瀏覽"),
                "description": "瀏覽來源中的資料夾與項目。", "links": links,
                "items": cards, "total": 0 if excluded else len(data) if current_batch else pagination.get("total", len(data)),
                "previous_url": None if excluded else pagination.get("previous_url"), "next_url": None if excluded else pagination.get("next_url"),
                "error": metadata.get("error"), "batch_only": current_batch or metadata.get("category") == "stream"},
        view=browse_view(), item_type_labels=ITEM_TYPE_LABELS, media_scope=media_scope,
        **sidebar_context(database, CatalogQuery.create(sources=current_sources(),
            mode=mode,
            favorite=request.args.get('favorite'), unviewed=request.args.get('unviewed')),
            eagle_allowed=bool(get_feature_flags().get('eagle')) and CatalogService(database)._eagle_allowed()),
    ), metadata.get("status_code", 200)


def render_source_error(message):
    return render_source_browse(metadata={"name": "來源暫時無法使用", "error": message, "status_code": 500}, data=[])


def render_catalog_browse(**context):
    return _render_catalog_surface('browse.html', context)


def render_gallery_batch(**context):
    return _render_catalog_surface('components/_gallery_batch.html', context)


def render_album_detail(**context):
    return _render_catalog_surface('album_detail.html', context)


def _render_catalog_surface(template, context):
    for item in context["payload"]["items"]:
        item["catalog_item"] = True
        item["sources"] = context["query"].sources
    return render_template(
        template, browse={"kind": "catalog", "heading": "我的收藏",
        "description": "選個主題，接著逛自己的文章、影片與圖片。", "links": [],
        "items": context["payload"]["items"], "total": context["payload"]["total_estimate"],
        "next_url": context["next_url"], "previous_url": None},
        media_scope=context["query"].media or (context["query"].item_type if context["query"].item_type in {"image", "video"} else ""), **context,
    )


def render_media_detail(**context):
    media, metadata = context["media"], context["metadata"]
    origin = context.pop("catalog_origin", None)
    local_source = context.pop('local_source', None)
    from .image_viewer import image_viewer_context

    item_id = None
    targets = []
    if origin:
        from .database import request_database
        from .browse_modes import current_mode
        from .detail_recommendations import detail_query
        from src.flowinone.catalog.modes import ModeService
        from src.flowinone.catalog.query import CatalogQuery
        from src.flowinone.catalog.reading import ReadingService
        from src.flowinone.catalog.reading_web import media_reader
        from src.flowinone.catalog.targets import BrowseTargetService
        from src.flowinone.catalog.topic_collection_web import topic_cards

        database = request_database()
        modes = ModeService(database)
        record = {**media, **metadata, 'relative_path': origin[1]}
        if local_source and metadata.get('path'):
            record['url'] = metadata['path']
        modes.require_origin(*origin, current_mode(), record)
        context['related_items'] = modes.filter_records(context.get('related_items') or [], origin[0], current_mode())
        reading = ReadingService(database)
        item_id = reading.for_origin(*origin, local_source=local_source)
        context['media_reader'] = media_reader(item_id)
        if item_id:
            try:
                item = reading.catalog.get(item_id)
            except LookupError:
                item = None
            context['favorite_item'] = item
            if item:
                query = detail_query()
                context['topic_collections'] = topic_cards(reading.catalog, item_id, query, include_parent=True)
                if origin[0] in query.sources and reading.visible(item_id, CatalogQuery.create(sources=query.sources)):
                    targets = BrowseTargetService(database).for_item(
                        item_id, sources=query.sources, eagle_allowed=reading.catalog._eagle_allowed(), context=query,
                    )
    parent = (safe_browse_return(request.args.get("return_to")) or safe_browse_return(media.get("parent_url"))
              or url_for('catalog.navigator_page'))
    context['image_viewer'] = image_viewer_context(origin, item_id, parent)
    context.setdefault("title", f"{metadata.get('name') or media.get('name') or '項目詳情'} · Flowinone")
    return render_template("detail.html", detail={
        "kind": context["media_kind"], "title": metadata.get("name") or media.get("name"),
        "source_label": " · ".join(filter(None, (SOURCE_LABELS.get(origin[0]) if origin else None, ITEM_TYPE_LABELS[context["media_kind"]]))),
        "description": metadata.get("description"), "tags": metadata.get("tags") or [],
        "parent_url": parent,
        "thumbnail_url": media.get("thumbnail_route"), "source_url": media.get("source_url"),
        "mime_type": media.get("mime_type"), "download_url": media.get("download_url"),
        "original_url": media.get("original_url"),
        "browse_targets": targets,
    }, notice=request.args.get("notice"), **context)


def detail_browse_targets(source, key):
    from .database import request_database
    from src.flowinone.catalog.targets import BrowseTargetService
    from .detail_recommendations import detail_query

    context = detail_query()
    return BrowseTargetService(request_database()).for_origin(source, key, sources=context.sources,
                                                             context=context)


def safe_browse_return(value):
    if not value or len(value) > 4000 or "\\" in value:
        return None
    try:
        target = urlsplit(value)
    except ValueError:
        return None
    if target.scheme or target.netloc or not target.path.startswith("/"):
        return None
    allowed = ("/navigator/", "/albums/", "/both/", "/chrome/", "/chrome_youtube/", "/EAGLE_", "/folders/", "/library/")
    return value if target.path in {"/", "/search", "/navigator"} or target.path.startswith(allowed) else None


def render_resource_detail(**context):
    resource = context["resource"]
    from .database import request_database
    from .browse_modes import current_mode
    from src.flowinone.catalog.modes import ModeService
    ModeService(request_database()).require_origin('resources', resource['id'], current_mode(), resource)
    current_context = context.get("current_context") or {}
    from .common import catalog_related_for_origin

    related = catalog_related_for_origin("resources", resource["id"])
    return render_template("detail.html", detail={
        "kind": "resource", "title": resource["title"],
        "source_label": f"{context['resource_type_labels'].get(resource['source_type'], resource['source_type'])} · {resource.get('domain') or '網站'}",
        "description": resource.get("summary_one_line") or resource.get("description"),
        "tags": resource.get("tag_names") or [], "thumbnail_url": resource.get("thumbnail_url"),
        "parent_url": current_context.get("return_url") or url_for("catalog.navigator_page", scope="all"),
        "original_url": resource.get("original_url"),
        "browse_targets": detail_browse_targets("resources", resource["id"]),
    }, related_items=related, **context)


def management_context(database, facets):
    """The management shell owns source sync/watch/analysis controls."""
    from pathlib import Path
    from src.flowinone.catalog.presentation import SOURCE_LABELS as catalog_labels, bookmark_source_health
    from src.flowinone.catalog.query import CATALOG_SOURCES, CatalogQuery
    from src.flowinone.catalog.similarity import CatalogSimilarityService
    from src.flowinone.catalog.watch import CatalogSourceWatcher
    from src.flowinone.catalog.eagle_library import EagleLibraryService
    from src.flowinone.config import CHROME_BOOKMARK_PATH

    return {
        "query": CatalogQuery.create(scope="all"), "payload": {"facets": facets},
        "catalog_sources": [{"key": source, "label": catalog_labels[source]} for source in CATALOG_SOURCES],
        "source_watch_status": CatalogSourceWatcher(database).status(),
        "similarity_status": CatalogSimilarityService(database).status(),
        "eagle_library": EagleLibraryService(database).status(),
        "bookmark_source_health": bookmark_source_health(Path(CHROME_BOOKMARK_PATH),
            facets["sync"].get("bookmarks", {}), facets["sources"].get("bookmarks", 0)),
        "eagle_available": get_feature_flags().get("eagle"), "maintenance_open": True,
    }
