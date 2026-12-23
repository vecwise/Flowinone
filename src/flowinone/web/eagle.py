"""Eagle source browsing, search, stream, and detail routes."""

from __future__ import annotations

from flask import Blueprint, abort, redirect, request, url_for

from src.file_handler import (
    ExternalServiceError,
    MediaNotFound,
    get_eagle_folders,
    get_eagle_image_details,
    get_eagle_images_by_folderid,
    get_eagle_images_by_smart_folder_id,
    get_eagle_images_by_tag,
    get_eagle_smart_folders,
    get_eagle_stream_items,
    get_eagle_tags,
    get_eagle_video_details,
    get_subfolders_info,
    search_eagle_items,
)

from .ui import render_media_detail, render_source_browse, render_source_error

from .common import (
    build_detail_actions,
    catalog_related_for_origin,
    normalize_current_url,
    require_feature,
    serialize_detail,
    serialize_payload,
    to_dict,
)
from .api import parse_query, validated_json
from .schemas import EagleStreamOutput, EagleStreamQuery


bp = Blueprint("eagle", __name__)


@bp.before_request
def protect_primary_library():
    from .database import request_database
    from src.flowinone.catalog.eagle_library import EagleLibraryService

    service = EagleLibraryService(request_database())
    if not service.visibility()["allowed"]:
        message = "目前 Eagle 不是主要庫或無法連線；已隱藏 Eagle 內容，請切回主要庫。"
        if request.path.startswith('/api/') or request.endpoint in {'eagle.trash_item', 'eagle.manage_folder'}:
            return {"error": message}, 409
        return render_source_browse(metadata={"name": "Eagle 主要庫保護", "error": message,
                                             "status_code": 409}, data=[])


def page_args() -> tuple[int, int]:
    try:
        offset = int(request.args.get("offset", 0))
        limit = int(request.args.get("limit", 120))
    except ValueError:
        abort(400, description="Invalid Eagle pagination")
    return max(0, offset), max(1, min(limit, 200))


def attach_pagination_urls(metadata: dict) -> None:
    pagination = metadata.get("pagination")
    if not pagination:
        return

    def page_url(offset):
        if offset is None:
            return None
        params = request.args.to_dict(flat=True)
        params.update({"offset": offset, "limit": pagination["limit"]})
        return url_for(request.endpoint, **(request.view_args or {}), **params)

    pagination["previous_url"] = page_url(pagination.get("previous_offset"))
    pagination["next_url"] = page_url(pagination.get("next_offset"))


def _attach_detail_urls(items: list[dict], current_url: str) -> list[dict]:
    for item in items:
        item_id = item.get("id")
        if not item_id:
            continue
        if item.get("media_type") == "video":
            item["url"] = url_for(
                "eagle.view_eagle_video", item_id=item_id, return_to=current_url
            )
        elif item.get("media_type") == "image":
            item["url"] = url_for(
                "eagle.view_eagle_image", item_id=item_id, return_to=current_url
            )
    return items


def _render_paginated(loader, *args):
    offset, limit = page_args()
    try:
        metadata, data = loader(*args, offset=offset, limit=limit)
    except MediaNotFound:
        abort(404)
    except ExternalServiceError as exc:
        return {"name": "來源暫時無法使用", "error": str(exc), "status_code": 500}, []
    metadata_dict, data_list = serialize_payload(metadata, data)
    attach_pagination_urls(metadata_dict)
    _attach_detail_urls(data_list, normalize_current_url())
    return metadata_dict, data_list


@bp.get("/EAGLE_folders/")
@require_feature("eagle")
def list_all_eagle_folder():
    try:
        metadata, data = get_eagle_folders()
    except ExternalServiceError as exc:
        return render_source_error(str(exc))
    metadata_dict, data_list = serialize_payload(metadata, data)
    return render_source_browse(metadata=metadata_dict, data=data_list)


@bp.app_template_global()
def eagle_tag_url(tag):
    # Browsers normalize dot segments, and a slash is not part of a single path segment.
    if "/" in tag or tag in {".", ".."}:
        return url_for("eagle.view_images_by_tag", tag=tag)
    return url_for("eagle.view_images_by_tag", target_tag=tag)


@bp.get("/EAGLE_tags/")
@require_feature("eagle")
def list_eagle_tags():
    try:
        metadata, tags = get_eagle_tags()
    except ExternalServiceError as exc:
        return render_source_error(str(exc))
    data = [
        {"id": tag["name"], "name": tag["name"], "media_type": "tag",
         "description": f"{tag.get('count') or 0} 個項目",
         "url": eagle_tag_url(tag["name"])}
        for tag in tags
    ]
    return render_source_browse(metadata=to_dict(metadata), data=data)


@bp.get("/EAGLE_smart_folders/")
@require_feature("eagle")
def list_eagle_smart_folders():
    try:
        metadata, data = get_eagle_smart_folders()
    except ExternalServiceError as exc:
        return render_source_error(str(exc))
    metadata_dict, data_list = serialize_payload(metadata, data)
    return render_source_browse(metadata=metadata_dict, data=data_list)


@bp.get("/EAGLE_smart_folder/<smart_folder_id>/")
@require_feature("eagle")
def view_eagle_smart_folder(smart_folder_id: str):
    metadata, data = _render_paginated(
        get_eagle_images_by_smart_folder_id, smart_folder_id
    )
    return render_source_browse(metadata=metadata, data=data)


@bp.get("/EAGLE_folder/<eagle_folder_id>/")
@require_feature("eagle")
def view_eagle_folder(eagle_folder_id: str):
    offset, limit = page_args()
    try:
        metadata, data = get_eagle_images_by_folderid(
            eagle_folder_id, offset=offset, limit=limit
        )
        data = get_subfolders_info(eagle_folder_id) + data
    except MediaNotFound:
        abort(404)
    except ExternalServiceError as exc:
        return render_source_error(str(exc))
    metadata_dict, data_list = serialize_payload(metadata, data)
    attach_pagination_urls(metadata_dict)
    _attach_detail_urls(data_list, normalize_current_url())
    return render_source_browse(metadata=metadata_dict, data=data_list)


@bp.get("/EAGLE_tag/")
@bp.get("/EAGLE_tag/<path:target_tag>/")
@require_feature("eagle")
def view_images_by_tag(target_tag: str | None = None):
    target_tag = target_tag or request.args.get("tag")
    if not target_tag:
        return redirect(url_for("eagle.list_eagle_tags"))
    metadata, data = _render_paginated(get_eagle_images_by_tag, target_tag)
    return render_source_browse(metadata=metadata, data=data)


@bp.get("/search")
@require_feature("eagle")
def search_eagle():
    keyword = request.args.get("query", "").strip()
    if not keyword:
        return redirect(request.referrer or url_for("local.index"))
    metadata, data = _render_paginated(search_eagle_items, keyword)
    return render_source_browse(metadata=metadata, data=data)


@bp.get("/EAGLE_stream/")
@require_feature("eagle")
def eagle_stream():
    try:
        offset = max(0, int(request.args.get("offset", 0)))
        limit = max(1, min(60, int(request.args.get("limit", 24))))
    except ValueError:
        abort(400, description="Invalid Eagle pagination")
    try:
        data = [to_dict(item) for item in get_eagle_stream_items(offset=offset, limit=limit)]
    except ExternalServiceError as exc:
        return render_source_error(str(exc))
    _attach_detail_urls(data, normalize_current_url())
    metadata = {"name": "Eagle 串流", "category": "stream", "pagination": {
        "previous_url": url_for("eagle.eagle_stream", offset=max(0, offset-limit), limit=limit, view=request.args.get("view")) if offset else None,
        "next_url": url_for("eagle.eagle_stream", offset=offset+len(data), limit=limit, view=request.args.get("view")) if len(data) == limit else None,
        "total": len(data),
    }}
    return render_source_browse(metadata=metadata, data=data)


@bp.get("/api/EAGLE_stream/")
@require_feature("eagle")
def eagle_stream_data():
    query = parse_query(EagleStreamQuery)
    offset = query.offset
    limit = query.limit
    try:
        data = get_eagle_stream_items(offset=offset, limit=limit)
    except ExternalServiceError as exc:
        abort(500, description=str(exc))
    items = []
    for item in (to_dict(value) for value in data):
        item_id = item.get("id")
        if not item_id:
            continue
        endpoint = (
            "eagle.view_eagle_video"
            if item.get("media_type") == "video"
            else "eagle.view_eagle_image"
        )
        items.append(
            {
                "id": item_id,
                "name": item.get("name"),
                "thumbnail_route": item.get("thumbnail_route"),
                "detail_url": url_for(endpoint, item_id=item_id),
                "media_type": item.get("media_type"),
                "ext": item.get("ext"),
            }
        )
    return validated_json(
        {"items": items, "nextOffset": offset + len(items)}, EagleStreamOutput
    )


def _render_eagle_detail(item_id: str, media_kind: str):
    loader = get_eagle_video_details if media_kind == "video" else get_eagle_image_details
    try:
        metadata, detail = loader(item_id)
    except MediaNotFound:
        abort(404)
    except ExternalServiceError as exc:
        return render_source_error(str(exc))
    metadata_dict = to_dict(metadata)
    detail_dict = serialize_detail(detail)
    detail_dict["parent_url"] = (
        request.args.get("return_to") or request.referrer or url_for("local.index")
    )
    if media_kind == "video":
        from src.file_handler.eagle_integration import _extract_folder_ids
        from src.flowinone.catalog.video_web import render_source_video

        return render_source_video("eagle", item_id, metadata_dict, detail_dict,
                                   folder_ids=_extract_folder_ids(metadata_dict.get("folders") or []))
    return render_media_detail(
        media_kind=media_kind,
        catalog_origin=("eagle", item_id),
        media=detail_dict,
        metadata=metadata_dict,
        related_items=catalog_related_for_origin("eagle", item_id),
        recommended_actions=build_detail_actions(media_kind, metadata_dict),
    )


@bp.get("/EAGLE_video/<item_id>/")
@require_feature("eagle")
def view_eagle_video(item_id: str):
    return _render_eagle_detail(item_id, "video")


@bp.get("/EAGLE_image/<item_id>/")
@require_feature("eagle")
def view_eagle_image(item_id: str):
    return _render_eagle_detail(item_id, "image")


@bp.post('/EAGLE_item/trash', defaults={'eagle_folder_id': None})
@bp.post('/EAGLE_folder/<eagle_folder_id>/trash')
@require_feature('eagle')
def trash_item(eagle_folder_id):
    from .database import request_database
    from .eagle_trash import move_to_trash

    return move_to_trash(request_database(), eagle_folder_id)


@bp.post('/EAGLE_folder/manage')
@require_feature('eagle')
def manage_folder():
    from .database import request_database
    from . import eagle_folder_actions

    return eagle_folder_actions.manage_folder(request_database())
