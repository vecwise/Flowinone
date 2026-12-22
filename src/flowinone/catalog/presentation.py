"""Choose safe source-specific launch targets for Catalog results."""

from __future__ import annotations

import os
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qs, parse_qsl, quote, unquote, urlsplit, urlencode, urlunsplit

from src.flowinone.web.browse_urls import safe_browse_return
from flask import g, has_request_context, request

from src.flowinone.bookmarks.auto_tags import FOLDER_TAG_PREFIX
from src.file_handler.eagle_integration import _extract_folder_ids
from src.file_handler.models import AccessDenied
from src.file_handler.paths import (
    DEFAULT_THUMBNAIL_ROUTE, DEFAULT_VIDEO_THUMBNAIL_ROUTE,
    _build_thumbnail_route, _media_thumbnail_candidates, _safe_relative_path,
)
from src.file_handler.thumbnails.store import get_thumbnail_store
from src.file_handler.thumbnails.retry import resolve_bookmark_ids

from .albums import album_content_query, album_detail_link
from .browse import CatalogService
from .folders import local_root
from .site_domains import site_domain_from_url
from .query import CatalogQuery
from .query_params import query_pairs

SOURCE_LABELS = {
    "local": "本機",
    "eagle": "EAGLE",
    "bookmarks": "Chrome 書籤",
    "resources": "新增網址",
}
BOOKMARK_THUMBNAIL_ROUTE = re.compile(r"^/api/bookmark-thumbnails/([0-9a-f]{40})/image$")


def _card_description(value: object, folder_path: str = "") -> str:
    description = " ".join(str(value or "").split())
    return description[:180] if description and description != folder_path else ""


def _card_thumbnail(item, origin, metadata, *, album_reading=False):
    reference = metadata.get("thumbnail_ref") or item.get("thumbnail_ref")
    source = origin["source_kind"]
    kind = item.get("item_type")
    if (source == 'local' and kind in {'image', 'video'} and reference
            and reference.startswith(('/serve_image/', '/serve_thumbnail/'))):
        path = unquote((urlsplit(reference).path if reference.startswith('/serve_thumbnail/') else reference).split('/', 2)[2])
        stored = Path(path if os.name == 'nt' else '/' + path.lstrip('/'))
        # An indexed relative path can still resolve after moving a library root.
        if not stored.is_file() and not any(Path(candidate).is_file() for candidate in _media_thumbnail_candidates(stored)):
            reference = None
    eagle_album_cover = source == 'eagle' and (kind == 'album' or (kind == 'image' and album_reading))
    if source in {'local', 'eagle'} and kind in {'image', 'album'} and reference and reference.startswith('/serve_thumbnail/'):
        url = urlsplit(reference)
        values = dict(parse_qsl(url.query))
        values['fallback'] = 'album' if eagle_album_cover else 'placeholder'
        return urlunsplit(url._replace(query=urlencode(values)))
    if source == "eagle" and reference and reference.startswith("/serve_image/"):
        legacy_path = reference.removeprefix("/serve_image/")
        path = unquote(legacy_path)
        if path != legacy_path and Path('/' + legacy_path.lstrip('/')).is_file():
            path = legacy_path
        # Older Eagle records store either the raw original path or a guessed MP4 poster.
        if kind == "video" and path.endswith("_thumbnail.png"):
            path = path.removesuffix("_thumbnail.png") + ".mp4"
        if eagle_album_cover:
            return _build_thumbnail_route(path) + '?fallback=album'
        return _build_thumbnail_route(path, fallback_to_original=kind == 'video' or Path(path).stem.endswith('_thumbnail'))
    if source != "local" or kind not in {"image", "video"}:
        return reference
    if kind == "image" and reference and reference.startswith("/serve_image/"):
        path = unquote(reference.removeprefix("/serve_image/"))
        return _build_thumbnail_route(path, fallback_to_original=False)
    if reference and reference not in {DEFAULT_THUMBNAIL_ROUTE, DEFAULT_VIDEO_THUMBNAIL_ROUTE}:
        return reference
    try:
        relative = _safe_relative_path(origin.get("source_path") or "")
        selected = parse_qs(urlsplit(origin.get("detail_uri") or "").query).get("src", ["external"])[0]
    except (AccessDenied, ValueError):
        return reference
    root = local_root(selected) if relative else None
    return _build_thumbnail_route(root / relative, fallback_to_original=False) if root else reference


def image_reader_url(item_id, source, mode, back=None):
    from flask import url_for
    from src.flowinone.web.ui_variants import ui_href

    return ui_href(url_for('catalog.image_reader', item_id=item_id, source=source,
                           mode=mode or None, return_to=back))


def reader_uri(item, query):
    """Prefer the in-app reader while keeping the original launch URI available."""
    if item.get('album_detail_uri'):
        return item['album_detail_uri']
    if item.get('watch_uri'):
        return item['watch_uri']
    launch = item.get('launch_uri')
    if not has_request_context():
        return launch
    from .video_playback import video_watch_url

    native = item.get('launch_source') in {'local', 'eagle'}
    back = safe_browse_return(parse_qs(urlsplit(launch or '').query).get('return_to', [None])[0]) if native else None
    if item.get('media_category') == 'video':
        return video_watch_url(item['id'], query.mode, back, sources=query.sources)
    if native and item['item_type'] == 'image':
        return image_reader_url(item['id'], item['launch_source'], query.mode, back)
    return launch


def visible_items(service: CatalogService, payload: dict, query: CatalogQuery, *, collection_return=None) -> list[dict]:
    """Decorate canonical rows with a source-specific, usable launch target."""
    visible_items = []
    origins_by_item = service.get_origins_for_items(
        (item["id"] for item in payload["items"]), folder=query.folder, archive=query.archive
    )
    browse_return = collection_return
    if has_request_context() and (request.path.rstrip('/') == '/navigator' or request.path.startswith('/albums/')):
        browse_return = request.full_path.rstrip('?')
        if query.channel and query.mode and 'mode' not in request.args:
            browse_return += ('&' if '?' in browse_return else '?') + urlencode({'mode': query.mode})
    primary = None
    if has_request_context() and any('eagle' in row for row in origins_by_item.values()):
        from .eagle_library import EagleLibraryService
        primary = EagleLibraryService(service.database).primary()
    bookmark_thumbnails: list[tuple[dict, str]] = []
    for item in payload["items"]:
        available = origins_by_item.get(item["id"], {})
        if query.mode == 'music':
            available = {source: origin for source, origin in available.items() if source == 'bookmarks'}
        if 'bookmarks' in available:
            from .bookmark_downloads import reserved_bookmark
            bookmark = available['bookmarks']
            item['download_reserved'] = reserved_bookmark(bookmark.get('original_url') or bookmark.get('detail_uri'))
        item['bookmark_archived'] = any(origin.get('bookmark_archived') for origin in available.values())
        item['has_bookmark_origin'] = item['bookmark_archived'] or 'bookmarks' in available
        origins = []
        preferred_sources = list(query.sources)
        if (
            query.q
            and (item.get("match_reason") or {}).get("field") == "content"
            and "resources" in preferred_sources
            and len(preferred_sources) > 1
        ):
            preferred_sources.remove("resources")
            preferred_sources.insert(0, "resources")
        for source in preferred_sources:
            origin = available.get(source)
            if origin:
                origins.append(origin)
        if not origins:
            for source in item.get("sources") or available:
                origin = available.get(source)
                if origin:
                    origins.append(origin)
        chosen = origins[0] if origins else None
        if not chosen:
            continue
        metadata = chosen.get("metadata") or {}
        source = chosen["source_kind"]
        item["launch_source"] = source
        item["launch_source_label"] = SOURCE_LABELS[source]
        item["launch_uri"] = (
            chosen.get("original_url") or chosen.get("detail_uri")
            if source == "bookmarks"
            else chosen.get("detail_uri")
        )
        item["original_uri"] = chosen.get("original_url") if source in {"bookmarks", "resources"} else None
        item["resource_detail_uri"] = (available.get("resources") or {}).get("detail_uri")
        item["thumbnail_ref"] = _card_thumbnail(item, chosen, metadata, album_reading=query.album_reading)
        if item.get("item_type") in {"image", "video"} and source in {"local", "eagle"}:
            media_params = {"source": source}
            if query.channel or (query.mode and query.mode != 'general'):
                media_params["mode"] = query.mode
            if query.channel:
                media_params["channel"] = 'music' if query.mode == 'music' else query.channel
            item["media_uri"] = f"/catalog/items/{quote(item['id'], safe='')}/{item['item_type']}?{urlencode(media_params)}"
            # Native new-tab and no-script navigation bypass the preview's
            # context decoration, so the HTML link must carry it as well.
            if browse_return:
                destination = urlsplit(item['launch_uri'] or '')
                return_to = getattr(g, 'album_reader_url', None) or browse_return
                legacy_album = query.target.startswith('eagle_folder:') and request.args.get('return_to')
                if (item['item_type'] == 'image' and not query.album_reading and not legacy_album
                        and request.path.rstrip('/') == '/navigator'):
                    return_to += f"#item-{item['id']}"
                if (not destination.scheme and not destination.netloc
                        and destination.path.startswith(('/image/', '/video/', '/EAGLE_image/', '/EAGLE_video/'))
                        and len(return_to) <= 4000):
                    pairs = [(key, value) for key, value in parse_qsl(destination.query, keep_blank_values=True)
                             if key != 'return_to']
                    pairs.append(('return_to', return_to))
                    from src.flowinone.web.ui_variants import ui_href
                    item['launch_uri'] = ui_href(urlunsplit(destination._replace(query=urlencode(pairs))))
        item["media_width"] = metadata.get("width") or 0
        item["media_height"] = metadata.get("height") or 0
        item["thumbnail_is_fallback"] = source == "bookmarks" and not item["thumbnail_ref"]
        thumbnail_id = None
        if source == "bookmarks" and item["thumbnail_ref"]:
            match = BOOKMARK_THUMBNAIL_ROUTE.fullmatch(str(item["thumbnail_ref"]))
            if match:
                thumbnail_id = match.group(1)
        if source == 'bookmarks' and not thumbnail_id:
            ids = resolve_bookmark_ids(get_thumbnail_store(), [{'url': item['launch_uri'], 'title': item['title'],
                'folder_path': metadata.get('folder_path') or ''}])
            if ids:
                thumbnail_id = ids[0]
        if thumbnail_id:
            bookmark_thumbnails.append((item, thumbnail_id))
        item["folder_path"] = metadata.get("folder_path") or ""
        item["target_blank"] = source == "bookmarks"
        original = chosen.get('original_url') or item.get('original_url')
        item['menu_original'] = original if site_domain_from_url(original) else None
        if source == 'eagle':
            item['eagle_key'] = metadata.get('folder_id') or chosen['source_key']
            if primary and item['item_type'] in {'image', 'video'}:
                from src.flowinone.web.eagle_trash import management_ticket, supported_asset
                if supported_asset(metadata):
                    folder = None
                    if query.album_reading and query.target.startswith(f"eagle_folder:{primary['signature']}:"):
                        folder = query.target.split(':', 2)[2]
                    item['management_folder'] = folder
                    item['trash_ticket'] = management_ticket(primary['signature'], folder, {
                        'id': chosen['source_key'], 'title': item['title']})
            item['menu_folders'] = [metadata['folder_id']] if metadata.get('folder_id') else _extract_folder_ids(metadata.get('folders'))
        item["is_eagle_album"] = source == "eagle" and metadata.get("source_object") == "folder" and item["item_type"] == "album"
        if item["is_eagle_album"]:
            if primary and primary['signature'] == metadata.get('library_signature'):
                from src.flowinone.web.eagle_folder_actions import folder_ticket
                item['folder_ticket'] = folder_ticket(primary['signature'], item['eagle_key'], item['title'])
            item["image_count"] = int(metadata.get("image_count") or 0)
            pairs = query_pairs(album_content_query(
                metadata["library_signature"], metadata["folder_id"], sources=query.sources, mode=query.mode,
            ))
            if has_request_context():
                pairs.extend((key, request.args[key]) for key in ("shape", "names") if request.args.get(key))
            item["launch_uri"] = "/navigator/?" + urlencode(pairs)
        if item.get('media_category') == 'album':
            return_to = None
            if has_request_context() and request.path.rstrip('/') == '/navigator' and not query.album_reading:
                outer = [(key, value) for key, value in request.args.items(multi=True)
                         if key not in {'return_to', 'resume_scroll'}]
                if query.channel and query.mode and 'mode' not in request.args:
                    outer.append(('mode', query.mode))
                return_to = '/navigator/' + ('?' + urlencode(outer) if outer else '') + f"#item-{item['id']}"
                item['album_list_uri'] = return_to if len(return_to) <= 4000 else None
            item['album_detail_uri'] = album_detail_link(item, query, return_to=return_to)
            if item['is_eagle_album']:
                item['launch_uri'] = item['album_detail_uri']
        item["card_description"] = _card_description(item.get("description"), item["folder_path"])
        item["site_domain"] = ""
        item["site_mark"] = ""
        if source in {"bookmarks", "resources"}:
            try:
                domain = (urlsplit(item["original_uri"] or item["launch_uri"] or "").hostname or "").lower().removeprefix("www.")
            except ValueError:
                domain = ""
            item["site_domain"] = domain
            item["site_mark"] = domain[:2].upper() if domain else "↗"
            collection_path = item["folder_path"] if source == "bookmarks" else ""
        elif source == "local":
            relative = str(chosen.get("source_path") or "").replace("\\", "/")
            collection_path = relative.rpartition("/")[0]
            item['menu_root'] = parse_qs(urlsplit(chosen.get('detail_uri') or '').query).get('src', ['external'])[0]
        else:
            collection_path = ""
        item["collection_path"] = collection_path
        item["collection_label"] = collection_path.rsplit(" / ", 1)[-1].rsplit("/", 1)[-1] if collection_path else ""
        item["card_tags"] = [
            tag for tag in item.get("tags") or []
            if source != "bookmarks" or not tag.casefold().startswith(FOLDER_TAG_PREFIX)
        ][:2]
        item['member_tag_matches'] = [tag for tag in item.get('classification', {}).get('tags', {}).get('members', [])
            if item.get('is_eagle_album') and tag['name'].casefold() in query.tags and tag['count'] < tag['total']]
        visible_items.append(item)
    if (not query.album_reading and has_request_context()
            and (collection_return or request.endpoint in {'catalog.navigator_page', 'catalog.navigator_saved_view'})):
        from .video_durations import video_duration_label
        from .video_playback import video_option, video_watch_url

        for item in visible_items:
            if item.get('media_category') != 'video':
                continue
            back = safe_browse_return(browse_return + f"#item-{item['id']}") if browse_return else None
            item['watch_uri'] = video_watch_url(item['id'], query.mode, back)
            item['video_option'] = video_option(item, query.mode)
            item['duration_label'] = video_duration_label(item.get('duration_seconds'))
    for item in visible_items:
        item['reader_uri'] = reader_uri(item, query)
    if bookmark_thumbnails:
        statuses = {status['id']: status for status in get_thumbnail_store().get_statuses(
            media_id for _, media_id in bookmark_thumbnails
        )}
        for item, media_id in bookmark_thumbnails:
            state = statuses[media_id]
            item['thumbnail_id'] = media_id
            item['thumbnail_status'] = state['status']
            item['thumbnail_provider'] = state.get('provider')
            item["thumbnail_is_fallback"] = not state.get('thumbnail_url') or state.get('provider') == 'site-tile'
            if state.get('thumbnail_url'):
                item['thumbnail_ref'] = state['thumbnail_url']
    return visible_items


def bookmark_source_health(path: Path, sync_state: dict, indexed_count: int) -> dict[str, str | int]:
    """Describe whether the visible bookmark index still reflects its source."""
    raw_synced_at = sync_state.get("synced_at")
    synced_at = None
    if raw_synced_at:
        try:
            synced_at = datetime.fromisoformat(str(raw_synced_at).replace("Z", "+00:00"))
            if synced_at.tzinfo is None:
                synced_at = synced_at.replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    display_time = synced_at.astimezone().strftime("%Y-%m-%d %H:%M") if synced_at else "尚未同步"
    count = indexed_count
    try:
        source_mtime = path.stat().st_mtime
    except OSError:
        state = "unavailable"
    else:
        if sync_state.get("status") == "failed":
            state = "failed"
        elif not synced_at:
            state = "never_synced"
        elif source_mtime > synced_at.timestamp() + 1:
            state = "changed"
        else:
            state = "current"
    return {"state": state, "count": count, "synced_at": display_time}
