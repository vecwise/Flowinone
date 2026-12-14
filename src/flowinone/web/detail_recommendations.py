"""Carry the Navigator query through standalone details and their recommendations."""

from dataclasses import replace
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from flask import abort, request
from werkzeug.datastructures import MultiDict
from sqlalchemy import text

from src.flowinone.catalog.browse import CatalogService
from src.flowinone.catalog.discovery import DiscoveryService
from src.flowinone.catalog.presentation import visible_items
from src.flowinone.catalog.query import CatalogQuery
from src.flowinone.catalog.query_params import query_from_params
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
        query = query_from_params(args)
        return apply_source_preference(replace(query, cursor="", limit=48))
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


def related_for_origin(source_kind: str, source_key: str, limit: int = 12) -> list[dict]:
    database = request_database()
    with database.engine.connect() as conn:
        item_id = conn.execute(text(
            "SELECT catalog_item_id FROM catalog_origins WHERE source_kind=:source "
            "AND (source_key=:key OR source_path=:key) AND stale=0 "
            "ORDER BY CASE WHEN source_key=:key THEN 0 ELSE 1 END, id LIMIT 1"
        ), {"source": source_kind, "key": source_key}).scalar()
    if not item_id:
        return []
    query = detail_query()
    service = CatalogService(database)
    try:
        related = DiscoveryService(database).related_items(item_id, limit=limit, context=query)
    except LookupError:
        return []
    items = visible_items(service, {"items": related}, query)
    return [{
        **item,
        "url": with_browse_return(item.get("launch_uri") or item.get("primary_detail_uri") or item.get("original_url") or "#"),
        "thumbnail_route": item.get("thumbnail_ref"),
        "why": item["recommendation_reason"],
    } for item in items]
