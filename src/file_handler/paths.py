"""Path, URL, and type helpers for Flowinone file handling."""

import hashlib
import os
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

from src.flowinone.paths import data_dir

from .models import AccessDenied, FolderNotFound


IMAGE_EXTENSIONS = {"png", "jpg", "jpeg", "gif", "webp", "avif"}
VIDEO_EXTENSIONS = {"mp4", "mov", "avi", "mkv", "webm", "m4v"}
DEFAULT_THUMBNAIL_ROUTE = "/static/default_thumbnail.svg"
DEFAULT_VIDEO_THUMBNAIL_ROUTE = "/static/default_video_thumbnail.svg"
GENERATED_THUMBNAIL_DIR = str(data_dir() / "thumbnails" / "items")


def _normalize_source(src):
    return "external" if src == "external" else "internal"


def _normalize_slashes(path):
    return path.replace("\\", "/")


def _is_image_file(filename):
    return os.path.splitext(filename)[1].lower().lstrip(".") in IMAGE_EXTENSIONS


def _is_video_file(filename):
    return os.path.splitext(filename)[1].lower().lstrip(".") in VIDEO_EXTENSIONS


def _build_file_route(abs_path, src):
    normalized = _normalize_slashes(os.fspath(abs_path))
    quoted = quote(normalized, safe="/:")
    if _is_video_file(abs_path):
        return f"/serve_video/{quoted.lstrip('/')}"
    return f"/serve_image/{quoted.lstrip('/')}"


def _build_thumbnail_route(abs_path, *, fallback_to_original=True):
    path = quote(_normalize_slashes(os.fspath(abs_path)), safe="/:").lstrip("/")
    return f"/serve_thumbnail/{path}" + ("" if fallback_to_original else "?fallback=placeholder")


def _build_image_url(rel_path, src):
    normalized_src = _normalize_source(src)
    normalized_path = _normalize_slashes(rel_path or "")
    quoted_path = quote(normalized_path, safe="/")
    query = "?src=external" if normalized_src == "external" else "?src=internal"
    if quoted_path:
        return f"/image/{quoted_path}{query}"
    return f"/image/{query}"


def _build_folder_url(rel_path, src):
    normalized_src = _normalize_source(src)
    normalized_path = _normalize_slashes(rel_path or "")
    quoted_path = quote(normalized_path, safe="/")

    if normalized_src == "external":
        return f"/both/{quoted_path}" if quoted_path else "/"

    if quoted_path:
        return f"/both/{quoted_path}/?src=internal"
    return "/?src=internal"


def _build_video_url(rel_path, src):
    normalized = _normalize_slashes(rel_path)
    quoted_path = quote(normalized, safe="/")
    query = "?src=external" if _normalize_source(src) == "external" else "?src=internal"
    return f"/video/{quoted_path}{query}"


def _media_thumbnail_candidates(abs_path):
    base, _ = os.path.splitext(abs_path)
    extensions = ("png", "jpg", "jpeg", "webp", "gif", "avif")
    if not base.lower().endswith("_thumbnail"):
        for ext in extensions:
            yield f"{base}_thumbnail.{ext}"

    if _is_video_file(abs_path):
        for ext in extensions:
            yield f"{base}.{ext}"
        hashed_name = hashlib.sha1(os.path.abspath(abs_path).encode("utf-8", "ignore")).hexdigest()
        yield os.path.abspath(os.path.join(GENERATED_THUMBNAIL_DIR, f"{hashed_name}.jpg"))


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


def _resolve_cover_source(source: Path, root: Path) -> Path:
    """Recover an original from an older thumbnail URL within its library."""
    from_sidecar = source.stem.lower().endswith('_thumbnail')
    if source.is_file() and (not from_sidecar or _thumbnail_mimetype(source)):
        return source
    if from_sidecar:
        stem = source.stem[:-len('_thumbnail')]
        for ext in (*sorted(IMAGE_EXTENSIONS), *sorted(VIDEO_EXTENSIONS)):
            candidate = source.with_name(f'{stem}.{ext}')
            if candidate.is_file() and candidate.resolve().is_relative_to(root):
                return candidate
    # An indexed Eagle name can lag a rename. Each .info directory owns one item.
    eagle_item = (source.parent.suffix == '.info' and source.parent.parent.name == 'images'
                  and source.parent.parent.parent.suffix == '.library')
    if eagle_item and source.parent.is_dir():
        matches = _is_video_file if _is_video_file(source) else _is_image_file
        for candidate in sorted(source.parent.iterdir()):
            if candidate.name.startswith('.') or candidate.stem.lower().endswith('_thumbnail'):
                continue
            if matches(candidate) and candidate.is_file() and candidate.resolve().is_relative_to(root):
                return candidate
    return source


def _usable_cover_thumbnail(reference: str | None, root: Path) -> bool:
    """Check that an indexed Eagle cover can supply a thumbnail from this library."""
    if not reference or not reference.startswith('/serve_thumbnail/'):
        return False
    path = unquote(urlsplit(reference).path.removeprefix('/serve_thumbnail/'))
    source = Path(path if os.name == 'nt' else '/' + path.lstrip('/'))
    try:
        if not source.resolve().is_relative_to(root):
            return False
        source = _resolve_cover_source(source, root)
        if _is_image_file(source) and source.is_file() and _thumbnail_mimetype(source):
            return True
        if _is_video_file(source) and source.is_file():
            return True
        generated_root = data_dir().resolve() / 'thumbnails' / 'items'
        for candidate in _media_thumbnail_candidates(source):
            thumbnail = Path(candidate).resolve()
            if not (thumbnail.is_relative_to(root) or thumbnail.is_relative_to(generated_root)):
                continue
            if thumbnail.is_file() and _thumbnail_mimetype(thumbnail):
                return True
    except (OSError, RuntimeError, ValueError):
        return False
    return False


def _find_video_thumbnail(abs_video_path, src):
    for candidate in _media_thumbnail_candidates(abs_video_path):
        if os.path.isfile(candidate):
            return _build_file_route(candidate, src)
    return DEFAULT_VIDEO_THUMBNAIL_ROUTE


def _find_directory_thumbnail(abs_folder_path, src):
    for root, _, files in os.walk(abs_folder_path):
        for file_name in sorted(files):
            abs_file_path = os.path.join(root, file_name)
            if _is_image_file(file_name) or _is_video_file(file_name):
                return _build_thumbnail_route(abs_file_path)
    return DEFAULT_THUMBNAIL_ROUTE


def _collect_directory_entries(base_dir, relative_path, src,
                               folder_builder, image_builder, video_builder):
    normalized_src = _normalize_source(src)
    target_dir = os.path.join(base_dir, relative_path) if relative_path else base_dir
    if not os.path.isdir(target_dir):
        raise FolderNotFound(f"Directory not found: {target_dir}")

    try:
        entries = sorted(os.listdir(target_dir))
    except FileNotFoundError:
        raise FolderNotFound(f"Directory not found: {target_dir}")

    folders, files = [], []
    for entry in entries:
        if entry.startswith("."):
            continue
        abs_entry = os.path.join(target_dir, entry)
        rel_entry = os.path.relpath(abs_entry, base_dir)
        rel_entry = _normalize_slashes(rel_entry)

        if os.path.isdir(abs_entry):
            folders.append(folder_builder(entry, abs_entry, rel_entry, normalized_src))
        elif _is_image_file(entry):
            files.append(image_builder(entry, abs_entry, rel_entry, normalized_src))
        elif _is_video_file(entry):
            files.append(video_builder(entry, abs_entry, rel_entry, normalized_src))

    return folders + files


def _human_readable_size(num_bytes):
    if num_bytes < 1024:
        return f"{num_bytes} B"
    units = ["KB", "MB", "GB", "TB", "PB"]
    size = float(num_bytes)
    for unit in units:
        size /= 1024.0
        if size < 1024.0 or unit == units[-1]:
            return f"{size:.2f} {unit}"

    return f"{size:.2f} PB"


def _safe_relative_path(path):
    if not path:
        return ""
    normalized = _normalize_slashes(os.path.normpath(path))
    if normalized.startswith("../") or normalized == "..":
        raise AccessDenied(f"Path escapes base directory: {path}")
    if os.path.isabs(path):
        raise AccessDenied(f"Absolute paths are not allowed: {path}")
    return normalized
