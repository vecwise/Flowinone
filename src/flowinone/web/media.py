"""Local media serving and detail-view routes."""

from __future__ import annotations

import os
import platform
from collections.abc import Iterator
from pathlib import Path

from flask import Blueprint, abort, current_app, redirect, request, send_file

from src.flowinone import config
from src.file_handler.paths import IMAGE_EXTENSIONS, VIDEO_EXTENSIONS, _media_thumbnail_candidates
from src.flowinone.paths import data_dir

from src.file_handler import (
    AccessDenied,
    FolderNotFound,
    MediaNotFound,
    get_image_details,
    get_video_details,
    get_eagle_image_details,
    get_eagle_video_details,
    ExternalServiceError,
)

from .ui import render_media_detail

from .common import (
    build_detail_actions,
    catalog_related_for_origin,
    serialize_detail,
    to_dict,
)


bp = Blueprint("media", __name__)


@bp.get("/browse-media/<source>/<media_kind>/<path:key>")
def browse_media_content(source: str, media_kind: str, key: str):
    """Direct-source browsing uses the same contained media loaders as details."""
    if source not in {"local", "eagle"} or media_kind not in {"image", "video"}:
        abort(404)
    from .browse_modes import current_mode
    from .database import request_database
    from src.flowinone.catalog.modes import ModeService
    ModeService(request_database()).require_origin(source, key, current_mode(), {'source_path': key})
    try:
        if source == "eagle":
            from .common import get_feature_flags
            if not get_feature_flags().get("eagle"):
                abort(404)
            loader = get_eagle_video_details if media_kind == "video" else get_eagle_image_details
            _, detail = loader(key)
        else:
            selected = request.args.get("src", "external")
            if selected not in {"internal", "external"}:
                abort(404)
            loader = get_video_details if media_kind == "video" else get_image_details
            _, detail = loader(key, selected)
    except (AccessDenied, FolderNotFound, MediaNotFound, ExternalServiceError):
        abort(404)
    return redirect(detail.source_url)


def _allowed_media_roots() -> Iterator[Path]:
    roots = [
        Path(value).expanduser()
        for value in (config.DB_route_external, config.DB_route_internal)
        if value
    ]
    roots.append(data_dir())
    configured = current_app.config.get("FLOWINONE_MEDIA_ROOTS", ())
    if isinstance(configured, str):
        configured = configured.split(os.pathsep)
    roots.extend(Path(value).expanduser() for value in configured if value)
    yield from (root.resolve() for root in roots)
    try:
        from src.file_handler.eagle_integration import _get_eagle_library_path

        yield Path(_get_eagle_library_path()).expanduser().resolve()
    except Exception:
        # Eagle is optional; its root is only relevant when the local API is live.
        pass


def _absolute_media_path(media_path: str) -> Path:
    normalized = media_path.replace("\\", os.sep)
    if platform.system() != "Windows" and not normalized.startswith("/"):
        normalized = "/" + normalized
    return Path(normalized).expanduser()


def _send_media(path: Path, *, max_age: int = 3600, mimetype: str | None = None):
    response = send_file(path, conditional=True, max_age=max_age, mimetype=mimetype)
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


def _serve_media_by_full_path(media_path: str, extensions: set[str]):
    candidate = _absolute_media_path(media_path).resolve()
    if candidate.suffix.lower().lstrip(".") not in extensions:
        abort(404)
    if not candidate.is_file():
        abort(404)
    if not any(candidate.is_relative_to(root) for root in _allowed_media_roots()):
        abort(403)
    return _send_media(candidate)


def _thumbnail_mimetype(path: Path) -> str | None:
    """Eagle sometimes saves JPEG or WebP bytes under a PNG filename."""
    try:
        with path.open('rb') as thumbnail:
            header = thumbnail.read(32)
    except OSError:
        return None
    if header.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'image/png'
    if header.startswith(b'\xff\xd8\xff'):
        return 'image/jpeg'
    if header.startswith((b'GIF87a', b'GIF89a')):
        return 'image/gif'
    if header.startswith(b'RIFF') and header[8:12] == b'WEBP':
        return 'image/webp'
    if header[4:8] == b'ftyp' and any(header[offset:offset + 4] in (b'avif', b'avis')
                                     for offset in (8, 16, 20, 24, 28)):
        return 'image/avif'
    return None


@bp.get("/serve_thumbnail/<path:media_path>")
def serve_thumbnail_by_full_path(media_path: str):
    source = _absolute_media_path(media_path)
    ext = source.suffix.lower().lstrip(".")
    is_video = ext in VIDEO_EXTENSIONS
    is_image = ext in IMAGE_EXTENSIONS
    fallback = request.args.get("fallback")
    if not (is_video or is_image) and fallback not in {'placeholder', 'album'}:
        abort(404)
    original = source.resolve()
    root = next((root for root in _allowed_media_roots() if original.is_relative_to(root)), None)
    if root is None:
        abort(403)
    pending_album_cover = False

    cache_root = data_dir().resolve() / "thumbnails" / "items"
    for path in _media_thumbnail_candidates(source):
        thumbnail = Path(path)
        if not thumbnail.is_file():
            continue
        candidate = thumbnail.resolve()
        if candidate.is_relative_to(root) or candidate.is_relative_to(cache_root):
            if mimetype := _thumbnail_mimetype(candidate):
                return _send_media(candidate, mimetype=mimetype)

    if is_image:
        if fallback not in {'placeholder', 'album'} and original.is_file():
            # Revalidate so a newly added thumbnail can replace the original.
            if mimetype := _thumbnail_mimetype(original):
                return _send_media(original, max_age=0, mimetype=mimetype)
        if fallback in {'placeholder', 'album'}:
            from src.flowinone.catalog.media_thumbnails import (
                generated_image_cover, image_fingerprint, is_small_album_original, request_image_cover,
            )
            from src.flowinone.resource_library.database import DatabaseUpgradeRequired
            from .database import request_database

            fingerprint = image_fingerprint(original)
            if fingerprint:
                generated = generated_image_cover(original, fingerprint)
                if generated.is_file() and generated.resolve().is_relative_to(cache_root):
                    return _send_media(generated, max_age=0)
                if fallback == 'album' and is_small_album_original(original):
                    if mimetype := _thumbnail_mimetype(original):
                        return _send_media(original, max_age=0, mimetype=mimetype)
                try:
                    pending = request_image_cover(request_database(), original, root, fingerprint)
                    pending_album_cover = fallback == 'album' and pending
                except DatabaseUpgradeRequired:
                    pass
    filename = "default_video_thumbnail.svg" if is_video else "default_thumbnail.svg"
    response = current_app.send_static_file(filename)
    response.cache_control.max_age = 0
    if pending_album_cover:
        response.cache_control.no_store = True
        response.headers.add('Server-Timing', 'album-thumbnail-pending')
    return response


@bp.get("/serve_image/<path:image_path>")
def serve_image_by_full_path(image_path: str):
    return _serve_media_by_full_path(image_path, IMAGE_EXTENSIONS)


@bp.get("/serve_video/<path:video_path>")
def serve_video_by_full_path(video_path: str):
    return _serve_media_by_full_path(video_path, VIDEO_EXTENSIONS)


def _render_local_detail(path: str, media_kind: str):
    source = request.args.get("src", "external")
    loader = get_video_details if media_kind == "video" else get_image_details
    try:
        metadata, detail = loader(path, source)
    except AccessDenied:
        abort(403)
    except MediaNotFound:
        if media_kind != "video":
            abort(404)
        # Older Catalog origins recorded every Local item as external. Keep
        # those links usable when the file actually lives in the other root.
        alternate = "internal" if source == "external" else "external"
        try:
            metadata, detail = loader(path, alternate)
            source = alternate
        except AccessDenied:
            abort(403)
        except (FolderNotFound, MediaNotFound):
            abort(404)
    except FolderNotFound:
        abort(404)
    metadata_dict = to_dict(metadata)
    detail_dict = serialize_detail(detail)
    origin_key = detail_dict.get("relative_path") or path
    local_source = "external" if source == "external" else "internal"
    if media_kind == "video":
        from src.flowinone.catalog.video_web import render_source_video

        return render_source_video("local", origin_key, metadata_dict, detail_dict, local_source=local_source)
    return render_media_detail(
        media_kind=media_kind,
        catalog_origin=("local", origin_key),
        local_source=local_source,
        media=detail_dict,
        metadata=metadata_dict,
        related_items=catalog_related_for_origin("local", origin_key, local_source=local_source),
        recommended_actions=build_detail_actions(media_kind, metadata_dict),
    )


@bp.get("/video/<path:video_path>")
def view_video(video_path: str):
    return _render_local_detail(video_path, "video")


@bp.get("/image/<path:image_path>")
def view_image(image_path: str):
    return _render_local_detail(image_path, "image")
