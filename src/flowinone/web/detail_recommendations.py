"""Carry the Navigator query through standalone details and their recommendations."""

from dataclasses import replace
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from flask import abort, request
from werkzeug.datastructures import MultiDict

from src.flowinone.catalog.browse import CatalogService
from src.flowinone.catalog.discovery import DiscoveryService
from src.flowinone.catalog.presentation import visible_items
from src.flowinone.catalog.query import CatalogQuery
from src.flowinone.catalog.reading import ReadingService
from src.flowinone.catalog.query_params import query_from_params
from .browse_channels import VIDEO_WATCH_ENDPOINTS
from .browse_modes import apply_mode_preference
from .browse_sources import apply_source_preference
from .database import request_database


def browse_return() -> str | None:
    # Keep one original browse destination; never nest detail URLs in return_to.
    from .ui import safe_browse_return

    return safe_browse_return(request.values.get("return_to"))


def detail_query() -> CatalogQuery:
    target = urlsplit(browse_return() or "")
    is_catalog = target.path.rstrip("/") == "/navigator" or target.path.startswith("/albums/")
    args = MultiDict(parse_qsl(target.query)) if is_catalog else request.args
    try:
        query = replace(query_from_params(args), cursor="", limit=48)
        if request.endpoint in VIDEO_WATCH_ENDPOINTS and ('source' in args or 'sources' in args):
            return apply_mode_preference(query)
        return apply_source_preference(query)
    except ValueError:
        abort(400, description="瀏覽條件格式不正確。")


def with_browse_return(url: str) -> str:
    target = urlsplit(url)
    return_to = browse_return()
    if not return_to or target.scheme or target.netloc:
        return url
    if not target.path.startswith(("/image/", "/video/", "/EAGLE_image/", "/EAGLE_video/", "/resources/", "/navigator/")):
        return url
    pairs = [(key, value) for key, value in parse_qsl(target.query) if key != "return_to"]
    pairs.append(("return_to", return_to))
    return urlunsplit(target._replace(query=urlencode(pairs)))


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
        "url": with_browse_return(item.get("launch_uri") or item.get("primary_detail_uri") or item.get("original_url") or "#"),
        "thumbnail_route": item.get("thumbnail_ref"),
        "why": item["recommendation_reason"],
    } for item in items]
