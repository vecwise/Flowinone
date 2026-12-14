"""Resource HTML pages and Blueprint registration."""

from __future__ import annotations

import math
from pathlib import Path
from urllib.parse import parse_qs, parse_qsl, urlencode, urlsplit

from src.flowinone.web.ui import render_resource_detail

from flask import Flask, abort, current_app, redirect, render_template, request, send_file, url_for

from src.flowinone.config import CHROME_BOOKMARK_PATH
from src.flowinone.catalog.browse import CatalogService
from src.flowinone.catalog.bookmark_media import bookmark_media_links
from src.flowinone.catalog.reading import ReadingService
from src.flowinone.web.browse_modes import current_mode

from . import api as _api  # Register JSON routes on the shared Blueprint.
from .ai import OpenAICompatibleClient
from .canonical import ensure_within
from .commands import register_resource_commands
from .http import bp, _database, _form_error, _list_params, _service, decorate_resource, import_uploaded_bookmarks
from .repository import ResourceNotFound
from .settings import get_resource_settings
from .versions import ResourceVersionService

RESOURCE_TYPE_LABELS = {
    "article": "文章",
    "web_page": "網頁",
    "video": "影片",
    "pdf": "PDF",
    "github": "GitHub",
    "image": "圖片",
    "social_post": "社群貼文",
    "unknown": "其他",
}


def _resource_current_context(resource_id: str) -> dict | None:
    """Keep only a local Navigator return URL on Resource detail pages."""
    raw = request.values.get("return_to", "")
    if not raw or len(raw) > 4000:
        return None
    try:
        target = urlsplit(raw)
    except ValueError:
        return None
    if target.scheme or target.netloc or target.path != "/navigator/":
        return None
    return_url = target.path + (f"?{target.query}" if target.query else "") + (f"#{target.fragment}" if target.fragment else "")
    params = parse_qs(target.query)
    context_id = params.get("context", [""])[0]
    saved = None
    if context_id:
        try:
            saved = CatalogService(_database()).get_saved_search(context_id)
        except LookupError:
            pass
    if saved:
        share_url = url_for(
            "catalog.navigator_saved_view", saved_search_id=saved["id"],
            view="list" if params.get("view") in (["list"], ["knowledge"]) else None,
            _external=True,
        )
    else:
        share_pairs = [(key, value) for key, value in parse_qsl(target.query) if key not in {"cursor", "resume_scroll", "context"}]
        share_url = url_for("catalog.navigator_page", _external=True) + "?" + urlencode(share_pairs)
    keyword = params.get("q", [""])[0]
    collection_label = ''
    collection_target = params.get('target', [''])[0]
    if collection_target.startswith('collection:'):
        from src.flowinone.catalog.targets import BrowseTargetService
        try:
            collection_label = BrowseTargetService(_database()).describe(collection_target)['label']
        except (ValueError, LookupError):
            pass
    return {
        "label": saved["label"] if saved else collection_label or "目前條件",
        "return_label": f'返回{collection_label}' if collection_label else '返回收藏',
        "named": bool(saved),
        "summary": f"搜尋「{keyword}」" if keyword else "接續收藏瀏覽",
        "share_url": share_url,
        "clear_url": url_for("resource_library.resource_detail", resource_id=resource_id),
        "return_url": return_url,
    }


@bp.get("/resources/")
def resource_index():
    # Keep old Resource search bookmarks working through the shared Catalog index.
    if request.args.get("q", "").strip():
        search_params = {
            "scope": "all",
            "source": "resources",
            "q": request.args["q"].strip(),
        }
        if request.args.get("source_type", "").strip():
            search_params["type"] = request.args["source_type"].strip()
        return redirect(url_for("catalog.navigator_page", **search_params))
    service = _service()
    params = _list_params()
    page = service.repository.list(**params)
    return render_template(
        "manage.html",
        management="resources",
        title="新增資源 · Flowinone",
        resources=[decorate_resource(item) for item in page.items],
        page=page,
        page_count=max(1, math.ceil(page.total / page.per_page)),
        stats=service.repository.stats(),
        maintenance_open=request.args.get("manage") == "1" or bool(request.args.get("page")),
        filters=params,
        notice=request.args.get("notice"),
        error=request.args.get("error"),
        resource_type_labels=RESOURCE_TYPE_LABELS,
    )


@bp.post("/resources/")
def resource_create():
    try:
        result = _service().create_url(
            request.form.get("url", ""),
            title=request.form.get("title", ""),
            enqueue=request.form.get("enqueue", "1") != "0",
        )
    except Exception as exc:
        return _form_error("resource_library.resource_index", exc)
    return redirect(
        url_for(
            "resource_library.resource_detail",
            resource_id=result["resource"]["id"],
            notice="資源已加入",
        )
    )


@bp.post("/resources/enrich-selection")
def resource_enrich_selection():
    return_params = {
        key: request.args[key]
        for key in ("q", "source_type", "page")
        if request.args.get(key)
    }
    return_params["manage"] = "1"
    try:
        count = _service().enqueue_selected_enrichment(request.form.getlist("resource_id"))
    except ResourceNotFound:
        return redirect(url_for("resource_library.resource_index", error="找不到所選資源", **return_params))
    except ValueError as exc:
        return redirect(url_for("resource_library.resource_index", error=str(exc), **return_params))
    return redirect(url_for("resource_library.resource_index", notice=f"已排入 {count} 筆資源的擷取工作", **return_params))


@bp.post("/resources/import/chrome")
def resource_import_chrome():
    service = _service()
    path = Path(current_app.config.get("CHROME_BOOKMARK_PATH", CHROME_BOOKMARK_PATH))
    try:
        result = service.import_file_if_changed(
            path,
            format_hint="json",
            # Browsers omit an unchecked checkbox entirely.
            enqueue=request.form.get("enqueue") == "1",
        )
        message = (
            "Chrome 書籤沒有變更"
            if not result.get("changed")
            else (
                f"同步完成：新增 {result.get('created', 0)}、"
                f"既有 {result.get('duplicates', 0)}、失敗 {result.get('failed', 0)}"
            )
        )
    except Exception as exc:
        return _form_error("resource_library.resource_index", exc)
    return redirect(url_for("resource_library.resource_index", notice=message))


@bp.post("/resources/import/upload")
def resource_import_upload():
    upload = request.files.get("file")
    if upload is None or not upload.filename:
        return _form_error("resource_library.resource_index", ValueError("請選擇書籤檔案"))
    try:
        summary = import_uploaded_bookmarks(
            _service(),
            upload,
            format_hint=request.form.get("format"),
            enqueue=request.form.get("enqueue", "1") != "0",
        )
        message = (
            f"匯入完成：新增 {summary.created}、"
            f"既有 {summary.duplicates}、失敗 {summary.failed}"
        )
    except Exception as exc:
        return _form_error("resource_library.resource_index", exc)
    return redirect(url_for("resource_library.resource_index", notice=message))


@bp.get("/resources/<resource_id>/")
def resource_detail(resource_id: str):
    service = _service()
    try:
        resource = decorate_resource(service.repository.get(resource_id))
    except ResourceNotFound:
        abort(404)
    resource["extracted_text"] = service.repository.latest_content_text(resource_id)[:100_000]
    database = _database()
    content_versions = ResourceVersionService(database).list_versions(
        resource_id, limit=5
    )
    current_context = _resource_current_context(resource_id)
    reading = ReadingService(database)
    links = bookmark_media_links(
        reading.catalog, reading.for_origin('resources', resource_id), current_mode(),
        return_to=current_context['return_url'] if current_context else None,
    )
    return render_resource_detail(
        title=f"{resource['title']} · Flowinone",
        current_context=current_context,
        bookmark_media_links=links,
        resource=resource,
        content_versions=content_versions,
        jobs=service.jobs.list_for_resource(resource_id),
        ai_available=OpenAICompatibleClient().available,
        resource_type_labels=RESOURCE_TYPE_LABELS,
        notice=request.args.get("notice"),
        error=request.args.get("error"),
    )


@bp.get("/resources/<resource_id>/versions/")
def resource_versions(resource_id: str):
    service = _service()
    version_service = ResourceVersionService(_database())
    try:
        resource = decorate_resource(service.repository.get(resource_id))
        versions = version_service.list_versions(resource_id)
    except ResourceNotFound:
        abort(404)
    from_version = request.args.get("from", "")
    to_version = request.args.get("to", "")
    comparison = None
    comparison_error = None
    if not from_version and not to_version and len(versions) >= 2:
        from_version, to_version = versions[1]["id"], versions[0]["id"]
    if from_version or to_version:
        try:
            comparison = version_service.compare(
                resource_id,
                from_version_id=from_version,
                to_version_id=to_version,
            )
        except (LookupError, ValueError) as exc:
            comparison_error = str(exc)
    current_context = _resource_current_context(resource_id)
    return render_template(
        "detail.html", detail_view="versions", current_context=current_context,
        title=f"內容版本 · {resource['title']} · Flowinone",
        resource=resource,
        versions=versions,
        selected_from=from_version,
        selected_to=to_version,
        comparison=comparison,
        comparison_error=comparison_error,
        comparison_return_to=(current_context or {}).get("return_url"),
        detail_return_url=url_for("resource_library.resource_detail", resource_id=resource_id,
                                  return_to=(current_context or {}).get("return_url")),
    )


@bp.post("/resources/<resource_id>/tags")
def resource_tags(resource_id: str):
    return_to = (_resource_current_context(resource_id) or {}).get("return_url")
    raw = request.form.get("tags", "")
    tags = [value.strip() for value in raw.replace("，", ",").split(",") if value.strip()]
    try:
        _service().replace_tags(resource_id, tags)
    except Exception as exc:
        return _form_error("resource_library.resource_detail", exc, resource_id=resource_id, return_to=return_to)
    return redirect(
        url_for(
            "resource_library.resource_detail",
            resource_id=resource_id,
            notice="Tags 已更新",
            return_to=return_to,
        )
    )


@bp.post("/resources/<resource_id>/enrich")
def resource_enrich(resource_id: str):
    return_to = (_resource_current_context(resource_id) or {}).get("return_url")
    try:
        _service().enqueue_enrichment(
            resource_id,
            include_ai=request.form.get("include_ai") == "1",
            force=request.form.get("force") == "1",
        )
    except Exception as exc:
        return _form_error("resource_library.resource_detail", exc, resource_id=resource_id, return_to=return_to)
    return redirect(
        url_for(
            "resource_library.resource_detail",
            resource_id=resource_id,
            notice="已加入處理佇列",
            return_to=return_to,
        )
    )


@bp.get("/resources/<resource_id>/asset/<kind>")
def resource_asset(resource_id: str, kind: str):
    try:
        resource = _service().repository.get(resource_id)
    except ResourceNotFound:
        abort(404)
    path_value = (
        resource.get("thumbnail_path")
        if kind == "thumbnail"
        else resource.get("favicon_path")
    )
    if not path_value:
        abort(404)
    try:
        path = ensure_within(get_resource_settings().data_dir, Path(path_value))
    except ValueError:
        abort(403)
    if not path.is_file():
        abort(404)
    return send_file(path, conditional=True, max_age=3600)


def register_resource_library(app: Flask) -> None:
    """Register renderer routes, config defaults, and maintenance commands."""
    settings = get_resource_settings()
    app.config.setdefault("FLOWINONE_RESOURCE_DB_PATH", str(settings.database_path))
    app.config.setdefault("CHROME_BOOKMARK_PATH", CHROME_BOOKMARK_PATH)
    app.config.setdefault("FLOWINONE_RESOURCE_LINK_THUMBNAILS", True)
    app.config.setdefault("MAX_CONTENT_LENGTH", settings.max_download_bytes)
    app.register_blueprint(bp)
    register_resource_commands(app)


__all__ = ["bp", "decorate_resource", "register_resource_library"]
