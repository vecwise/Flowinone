"""Local filesystem media handling for Flowinone."""

import mimetypes
import os
from datetime import datetime

from src.flowinone.config import DB_route_internal, DB_route_external
from .models import (
    AccessDenied,
    FolderNotFound,
    MediaDetail,
    MediaEntry,
    MediaNotFound,
    PageMetadata,
)
from .paths import (
    DEFAULT_THUMBNAIL_ROUTE,
    _build_file_route,
    _build_folder_url,
    _build_image_url,
    _build_video_url,
    _collect_directory_entries,
    _find_directory_thumbnail,
    _find_video_thumbnail,
    _human_readable_size,
    _is_image_file,
    _is_video_file,
    _normalize_slashes,
    _normalize_source,
    _safe_relative_path,
)


def _build_folder_entry(display_name, abs_path, rel_path, src):
    return MediaEntry(
        name=display_name,
        thumbnail_route=_find_directory_thumbnail(abs_path, src),
        url=_build_folder_url(rel_path, src),
        item_path=os.path.abspath(abs_path),
        media_type="folder",
    )


def _build_image_entry(display_name, abs_path, rel_path, src):
    file_route = _build_file_route(abs_path, src)
    ext = os.path.splitext(display_name)[1].lstrip(".").lower()
    return MediaEntry(
        name=display_name,
        thumbnail_route=file_route,
        url=_build_image_url(rel_path, src),
        item_path=os.path.abspath(abs_path),
        media_type="image",
        ext=ext or None,
    )


def _build_video_entry(display_name, abs_path, rel_path, src):
    ext = os.path.splitext(display_name)[1].lstrip(".").lower()
    return MediaEntry(
        name=display_name,
        thumbnail_route=_find_video_thumbnail(abs_path, src),
        url=_build_video_url(rel_path, src),
        item_path=os.path.abspath(abs_path),
        media_type="video",
        ext=ext or None,
    )


def get_all_folders_info(src):
    """
    取得 DB_route 內的所有子資料夾資訊，符合 EAGLE API 格式
    src: internal or external
    """
    normalized_src = _normalize_source(src)
    base_dir = DB_route_external if normalized_src == "external" else DB_route_internal

    if not os.path.isdir(base_dir):
        raise FolderNotFound(base_dir)

    metadata = PageMetadata(
        name="All Collections",
        category="collections",
        tags=["collection", "group", "Main"],
        path="/" if normalized_src == "external" else "/?src=internal",
        thumbnail_route=DEFAULT_THUMBNAIL_ROUTE,
        filesystem_path=os.path.abspath(base_dir),
    )

    data = _collect_directory_entries(
        base_dir,
        "",
        normalized_src,
        folder_builder=_build_folder_entry,
        image_builder=_build_image_entry,
        video_builder=_build_video_entry
    )
    metadata.folders = [{
        "name": "Root",
        "url": _build_folder_url("", normalized_src)
    }]
    return metadata, data


def get_folder_images(folder_path, src=None):
    """
    取得指定資料夾內的所有圖片，符合 EAGLE API 格式
    從任意資料夾（base_dir + folder_path）中取得圖片
    """
    normalized_src = _normalize_source(src)
    safe_folder_path = _safe_relative_path(folder_path)
    base_dir = DB_route_external if normalized_src == "external" else DB_route_internal

    target_dir = os.path.join(base_dir, safe_folder_path) if safe_folder_path else base_dir
    if not os.path.isdir(target_dir):
        raise FolderNotFound(target_dir)
    
    metadata = PageMetadata(
        name=os.path.basename(safe_folder_path.rstrip("/")) if safe_folder_path else os.path.basename(os.path.normpath(base_dir)),
        category="folder",
        tags=[],
        path=_build_folder_url(safe_folder_path, normalized_src),
        thumbnail_route=_find_directory_thumbnail(target_dir, normalized_src),
        filesystem_path=os.path.abspath(target_dir)
    )

    data = _collect_directory_entries(
        base_dir,
        safe_folder_path,
        normalized_src,
        folder_builder=_build_folder_entry,
        image_builder=_build_image_entry,
        video_builder=_build_video_entry
    )
    return metadata, data


def get_video_details(video_path, src=None):
    """取得影片詳細資訊與播放所需路徑。"""
    return _get_local_media_details(video_path, src, "video")


def get_image_details(image_path, src=None):
    """取得圖片詳細資訊與展示所需路徑。"""
    return _get_local_media_details(image_path, src, "image")


def _get_local_media_details(path, src, kind):
    normalized_src = _normalize_source(src)
    relative_path = _safe_relative_path(path)
    base_dir = DB_route_external if normalized_src == "external" else DB_route_internal
    target_path = os.path.join(base_dir, relative_path) if relative_path else base_dir

    matches_type = _is_video_file if kind == "video" else _is_image_file
    if not os.path.isfile(target_path) or not matches_type(target_path):
        raise MediaNotFound(target_path)

    file_name = os.path.basename(relative_path or target_path)
    file_ext = os.path.splitext(file_name)[1].lstrip(".").lower() or None
    file_size = os.path.getsize(target_path)
    modified_time = datetime.fromtimestamp(os.path.getmtime(target_path))
    source_url = _build_file_route(target_path, normalized_src)
    if kind == "video":
        thumbnail_route = _find_video_thumbnail(target_path, normalized_src)
        detail_url = _build_video_url(relative_path, normalized_src)
        filesystem_path = os.path.dirname(target_path)
        default_mime_type = "video/mp4"
    else:
        thumbnail_route = source_url
        detail_url = _build_image_url(relative_path, normalized_src)
        filesystem_path = target_path
        default_mime_type = "image/jpeg"

    parent_relative = _normalize_slashes(os.path.dirname(relative_path))
    parent_url = _build_folder_url(parent_relative, normalized_src)
    folder_path = parent_relative or os.path.normpath(base_dir)
    folder_name = os.path.basename(folder_path) or parent_relative or "Root"
    folder_links = [{"name": folder_name, "url": parent_url}]

    metadata = PageMetadata(
        name=file_name,
        category=kind,
        tags=[],
        path=detail_url,
        thumbnail_route=thumbnail_route,
        filesystem_path=os.path.abspath(filesystem_path),
        folders=folder_links,
        ext=file_ext,
    )
    detail = MediaDetail(
        name=file_name,
        relative_path=relative_path,
        source_url=source_url,
        thumbnail_route=thumbnail_route,
        mime_type=mimetypes.guess_type(file_name)[0] or default_mime_type,
        size_bytes=file_size,
        size_display=_human_readable_size(file_size),
        modified_time=modified_time.strftime("%Y-%m-%d %H:%M"),
        parent_url=parent_url,
        download_url=source_url,
        folders=folder_links,
        ext=file_ext,
    )
    return metadata, detail


def has_db_main() -> bool:
    return os.path.isdir(DB_route_external)
