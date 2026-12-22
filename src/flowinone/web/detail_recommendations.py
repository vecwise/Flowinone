"""Carry the Navigator query through standalone details and their recommendations."""

from dataclasses import replace
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from src.flowinone.web.browse_urls import safe_browse_return
from flask import abort, request
from werkzeug.datastructures import MultiDict

from src.flowinone.catalog.browse import CatalogService
from src.flowinone.catalog.discovery import DiscoveryService
from src.flowinone.catalog.presentation import visible_items
from src.flowinone.catalog.query import CatalogQuery
from src.flowinone.catalog.reading import ReadingService
from src.flowinone.catalog.query_params import query_from_params
from .browse_modes import apply_mode_preference, current_mode, mode_for_url, with_browse_mode
from .browse_sources import explicit_sources
from .database import request_database


def browse_return() -> str | None:
    # Keep one original browse destination; never nest detail URLs in return_to.
    return safe_browse_return(request.values.get("return_to"))


def detail_query(*, inherit_browse=True) -> CatalogQuery:
    target = urlsplit((browse_return() if inherit_browse else None) or "")
    is_catalog = target.path.rstrip("/") == "/navigator" or target.path.startswith("/albums/")
    original = MultiDict(parse_qsl(target.query))
    args = original if is_catalog else request.args
    if not is_catalog and request.endpoint in {'catalog.image_reader', 'catalog.video_watch', 'catalog.album_page',
            'eagle.view_eagle_image', 'eagle.view_eagle_video', 'media.view_image', 'media.view_video'}:
        args = MultiDict(args)
        args['mode'] = current_mode()
    try:
        query = replace(query_from_params(args), cursor="", limit=48)
        if inherit_browse:
            query = replace(query, mode=current_mode())
        selected = explicit_sources()
        sources = selected if is_catalog else (() if selected else explicit_sources(original))
        # On /view/ the source selects this file, not the whole image sequence.
        if sources and request.endpoint != 'catalog.image_reader':
            query = replace(query, sources=sources)
        return apply_mode_preference(query)
    except ValueError:
        abort(400, description="瀏覽條件格式不正確。")


def with_browse_return(url: str) -> str:
    target = urlsplit(url)
    return_to = browse_return()
    if target.scheme or target.netloc:
        return url
    if not target.path.startswith(("/view/", "/watch/", "/albums/", "/image/", "/video/", "/EAGLE_image/", "/EAGLE_video/", "/resources/", "/navigator/")):
        return url
    if not return_to:
        return with_browse_mode(url, current_mode())
    pairs = [(key, value) for key, value in parse_qsl(target.query) if key != "return_to"]
    pairs.append(("return_to", return_to))
    destination = urlunsplit(target._replace(query=urlencode(pairs)))
    mode = current_mode()
    return with_browse_mode(destination, mode) if mode != mode_for_url(return_to) else destination


def related_for_origin(source_kind: str, source_key: str, limit: int | None = None, *, local_source=None) -> list[dict]:
    database = request_database()
    item_id = ReadingService(database).for_origin(source_kind, source_key, local_source=local_source)
    if not item_id:
        return []
    query = detail_query()
    if limit is None:
        from src.flowinone.catalog.bookmark_recommendations import BOOKMARK_RELATED_LIMIT

        limit = BOOKMARK_RELATED_LIMIT if query.sources == ('bookmarks',) else 12
    service = CatalogService(database)
    try:
        related = DiscoveryService(database).related_items(item_id, limit=limit, context=query, anchor_source=source_kind)
    except LookupError:
        return []
    items = visible_items(service, {"items": related}, query)
    return [{
        **item,
        "url": with_browse_return(item.get("reader_uri") or item.get("launch_uri") or item.get("primary_detail_uri") or item.get("original_url") or "#"),
        "thumbnail_route": item.get("thumbnail_ref"),
        "why": item["recommendation_reason"],
    } for item in items]
