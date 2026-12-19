"""Presentation adapters for shared page families; source loaders keep ownership of data."""

import json
from pathlib import Path
from urllib.parse import parse_qs, parse_qsl, unquote, urlencode, urlsplit, urlunsplit

from flask import render_template, request, url_for

from sqlalchemy import text

from src.flowinone.catalog.site_domains import site_domain_from_url
from .browse_urls import safe_browse_return
from .common import get_feature_flags
from .browse_sources import explicit_sources, with_sources
from .browse_modes import DEFAULT_MODE, browse_request_url, current_mode, with_browse_mode
from src.flowinone.catalog.media import media_category

ITEM_TYPE_LABELS = {
    "image": "圖片", "video": "影片", "bookmark": "書籤", "folder": "資料夾", "album": "漫畫／圖集",
    "tag": "標籤", "article": "文章", "web_page": "網頁", "pdf": "PDF",
    "github": "GitHub", "social_post": "社群貼文", "file": "檔案", "unknown": "其他",
}
SOURCE_LABELS = {"local": "本機", "eagle": "Eagle", "chrome": "Chrome 書籤"}


def browse_view(*, default: str = 'grid') -> str:
    view = request.args.get("view")
    if view in {"list", "continuous", "knowledge", "reader", "single", "linear"}:
        return "list"
    if view in {'grid', 'masonry'}:
        return view
    return default


def source_cards(data: list[dict], source: str, *, mode=None) -> list[dict]:
    """Translate direct-source records to the same card contract as Catalog results."""
    cards = []
    sources = explicit_sources()
    for index, item in enumerate(data):
        kind = item.get("media_type", "image")
        item_mode = item.get('browse_mode') if source == 'eagle' else None
        uri = item.get("url") or item.get("detail_url") or "#"
        if kind in {"image", "video"} and uri.startswith("/") and not uri.startswith("//"):
            target = urlsplit(uri)
            replace_keys = {'return_to', 'mode'} if item_mode else {'return_to'}
            pairs = [(key, value) for key, value in parse_qsl(target.query) if key not in replace_keys]
            pairs.append(("return_to", browse_request_url()))
            if item_mode:
                pairs.append(('mode', item_mode))
            uri = urlunsplit(("", "", target.path, urlencode(pairs), target.fragment))
        if kind in {'folder', 'tag'} and uri.startswith('/') and not uri.startswith('//'):
            uri = with_browse_mode(with_sources(uri, sources), mode)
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
            "card_description": item.get("description"), "ext": item.get("ext"),
            "menu_original": item.get("original_url") if site_domain_from_url(item.get("original_url")) else None,
            "card_tags": (item.get("tags") or [])[:4], "collection_path": path,
            "collection_label": path.rsplit(" / ", 1)[-1] if path else "",
            "thumbnail_id": item.get("id") if kind == "bookmark" else None,
            "thumbnail_status": item.get("thumbnail_status"), "sources": [],
            "thumbnail_provider": item.get("thumbnail_provider"),
            "duration_seconds": item.get("duration_seconds"), "ext": item.get("ext"),
            "browse_mode": item_mode,
            "media_uri": source_media_uri(uri, source, kind, mode=item_mode or mode),
            "media_width": item.get("width") or 0, "media_height": item.get("height") or 0,
        })
    return cards


def source_media_uri(uri, source, kind, *, mode=None):
    if source not in {"local", "eagle"} or kind not in {"image", "video"}:
        return None
    parsed = urlsplit(uri)
    prefix = f"/EAGLE_{kind}/" if source == "eagle" else f"/{kind}/"
    if parsed.scheme or parsed.netloc or not parsed.path.startswith(prefix):
        return None
    key = unquote(parsed.path[len(prefix):].rstrip("/"))
    return url_for("media.browse_media_content", source=source, media_kind=kind, key=key,
                   src=parse_qs(parsed.query).get("src", ["external"])[0] if source == "local" else None,
                   mode=mode)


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


def _eagle_management(database, metadata, cards, sources, *, excluded):
    from src.flowinone.catalog.albums import folder_album_targets

    current = request.view_args.get('eagle_folder_id')
    context = {'id': current, 'children': [], 'crumbs': []}
    if not current and request.endpoint != 'eagle.list_all_eagle_folder':
        return context
    children = [card for card in cards if card['item_type'] == 'folder']
    from src.flowinone.catalog.eagle_library import EagleLibraryService
    from .eagle_folder_actions import folder_ticket

    primary = EagleLibraryService(database).primary()
    if primary:
        for entry in children:
            entry['eagle_key'] = entry['id']
            entry['folder_ticket'] = folder_ticket(primary['signature'], entry['id'], entry['title'])
        if current:
            context['folder_ticket'] = folder_ticket(primary['signature'], current, metadata['name'])
            context['eagle_key'] = current
    if current:
        from src.file_handler.eagle_integration import _extract_folder_ids
        from .eagle_trash import management_ticket, supported_asset

        assets = {card['id']: card for card in cards if card['item_type'] in ('image', 'video')}
        if assets:
            with database.engine.connect() as conn:
                for key, catalog_id, original, meta in conn.execute(text("""
                    SELECT source_key,catalog_item_id,original_url,metadata_json FROM catalog_origins
                    WHERE source_kind='eagle' AND stale=0 AND source_key IN (SELECT value FROM json_each(:ids))
                """), {'ids': json.dumps(list(assets))}):
                    card = assets[key]
                    card['menu_id'] = catalog_id
                    if not card['menu_original'] and site_domain_from_url(original):
                        card['menu_original'] = original
                    folders = _extract_folder_ids(json.loads(meta or '{}').get('folders'))
                    card['menu_folders'] = [key for key in folders if key != current]
            for card in assets.values():
                if primary and supported_asset(card):
                    card['trash_ticket'] = management_ticket(primary['signature'], current, card)
        context['children'] = children
        cards[:] = [card for card in cards if card['item_type'] != 'folder']
        crumbs = [{'name': '全部資料夾', 'url': url_for('eagle.list_all_eagle_folder', source=sources)}]
        for folder in metadata.get('folders') or []:
            folder['url'] = url_for('eagle.view_eagle_folder', eagle_folder_id=folder['id'], source=sources)
            crumbs.append(folder)
        context['crumbs'] = crumbs
        context['path'] = ' / '.join([crumb['name'] for crumb in crumbs] + [metadata['name']])
    if not excluded:
        ids = {child['id'] for child in children}
        if current:
            ids.add(current)
        matches = folder_album_targets(database, ids)
        for entry in [context, *children]:
            if target := matches.get(entry['id']):
                album_id, mode = target
                back = request.full_path.rstrip('?')
                if entry is not context:
                    back += '#item-' + entry['id']
                entry['album_url'] = url_for('catalog.album_page', item_id=album_id, mode=mode,
                                             source=sources or ('eagle',), return_to=back)
    return context


def render_source_browse(*, metadata: dict, data: list[dict]):
    from .database import request_database
    from .browse_sources import current_sources
    from src.flowinone.catalog.query import CatalogQuery
    from src.flowinone.catalog.browse import CatalogService
    from src.flowinone.catalog.workbench import sidebar_context
    source = request.blueprint or "local"
    from src.flowinone.catalog.source_records import filter_source_records
    original_count = len(data)
    source_kind = 'bookmarks' if source == 'chrome' else source
    sources = explicit_sources()
    excluded = bool(sources and source_kind not in sources)
    database = request_database()
    mode = None if source == 'eagle' else current_mode()
    link_mode = mode if mode != DEFAULT_MODE else None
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
    media_gallery = request.endpoint == 'eagle.view_eagle_folder' and not metadata.get('error')
    cards = source_cards(data, source, mode=link_mode)
    eagle = None
    if source == 'eagle' and not metadata.get('error'):
        eagle = _eagle_management(database, metadata, cards, sources, excluded=excluded)
    categories = {item["media_category"] for item in cards}
    media_scope = next(iter(categories)) if len(categories) == 1 and not any(item["item_type"] in {"folder", "tag"} for item in cards) else ""
    pagination = metadata.get("pagination") or {}
    current_batch = filtered or bool(pagination)
    links = [{"label": "返回收藏", "url": url_for("catalog.navigator_page", scope="all", source=sources, mode=link_mode)}]
    if source == "eagle" and get_feature_flags().get("eagle"):
        links.extend({"label": label, "url": url_for(endpoint, source=sources, mode=link_mode)} for label, endpoint in (
            ("資料夾", "eagle.list_all_eagle_folder"), ("標籤", "eagle.list_eagle_tags"),
            ("智慧資料夾", "eagle.list_eagle_smart_folders"), ("串流", "eagle.eagle_stream"),
        ))
    def page_link(direction):
        return None if excluded else with_browse_mode(with_sources(pagination.get(direction), sources), link_mode)

    return render_template(
        "browse.html", eagle_management=eagle, title=metadata.get("name", "來源瀏覽"), metadata=metadata,
        browse={"kind": "source", "heading": metadata.get("name", "來源瀏覽"),
                "description": "瀏覽來源中的資料夾與項目。", "links": links,
                "items": cards, "total": len(cards),
                "previous_url": page_link("previous_url"), "next_url": page_link("next_url"),
                "error": metadata.get("error"), "batch_only": current_batch or metadata.get("category") == "stream"},
        view=browse_view(), item_type_labels=ITEM_TYPE_LABELS, media_scope=media_scope, media_gallery=media_gallery,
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


def render_resource_detail(**context):
    resource = context["resource"]
    from .database import request_database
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
