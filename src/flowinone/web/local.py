"""Local filesystem, index, and source-overview Flask routes."""

from __future__ import annotations

import json
import os
import platform
import subprocess
from pathlib import Path
from urllib.parse import unquote, urlencode, urlsplit

import click
from src.flowinone.web.browse_urls import safe_browse_return
from flask import Blueprint, abort, current_app, flash, jsonify, redirect, render_template, request, url_for

from src.flowinone.config import DB_route_external, DB_route_internal
from src.file_handler import (
    AccessDenied,
    BookmarkNotFound,
    ExternalServiceError,
    FolderNotFound,
    MediaNotFound,
    clear_thumbnails,
    fetch_items,
    get_all_folders_info,
    get_folder_images,
    update_missing_thumbnails,
)
from src.file_handler.sidecars import SidecarService
from src.flowinone.catalog.browse import CatalogService
from src.flowinone.catalog.query import CatalogQuery
from src.flowinone.web.database import request_database

from .ui import management_context, render_source_browse, render_source_error

from .common import (
    content_card_from_db_item,
    get_feature_flags,
    path_is_within_roots,
    require_feature,
    serialize_payload,
)


bp = Blueprint("local", __name__)
SYSTEM_NAME = platform.system()
IS_MACOS = SYSTEM_NAME == "Darwin"
IS_WINDOWS = SYSTEM_NAME == "Windows"


def _open_in_file_manager(target_path: str) -> None:
    if IS_MACOS:
        subprocess.Popen(["open", target_path])
    elif IS_WINDOWS:
        os.startfile(target_path)  # type: ignore[attr-defined]
    else:
        subprocess.Popen(["xdg-open", target_path])


def _render_media_view(folder_path: str, source: str | None = None):
    try:
        if source is None:
            metadata, data = get_folder_images(folder_path)
        else:
            metadata, data = get_folder_images(folder_path, source)
    except AccessDenied:
        abort(403)
    except (FolderNotFound, MediaNotFound, BookmarkNotFound):
        abort(404)
    except ExternalServiceError as exc:
        return render_source_error(str(exc))
    metadata_dict, data_list = serialize_payload(metadata, data)
    return render_source_browse(metadata=metadata_dict, data=data_list)


@bp.get("/")
def index():
    from .browse_modes import MODE_LABELS
    from .browse_sources import explicit_sources
    mode = request.args.get("mode")
    return redirect(url_for("catalog.collection_home", mode=mode if mode in MODE_LABELS else None,
                            source=explicit_sources()))


@bp.get("/library/sources/")
def source_management():
    facets = CatalogService(request_database()).facets(CatalogQuery.create(scope="all"))
    flags = get_feature_flags()
    sources = [
        {
            "key": key,
            "label": label,
            "count": facets["sources"].get(key, 0),
            "status": facets["sync"].get(key, {}).get("status", "idle"),
            "catalog_url": url_for("catalog.navigator_page", scope="all", source=key),
            "detail_url": url_for(endpoint) if flag is None or flags.get(flag) else None,
        }
        for key, label, flag, endpoint in (
            ("local", "本機", "db", "local.view_item_db"),
            ("eagle", "Eagle", "eagle", "eagle.eagle_stream"),
            ("bookmarks", "Chrome 書籤", "chrome", "chrome.view_chrome_root"),
            ("resources", "新增網址", None, "resource_library.resource_index"),
        )
    ]
    source_links = {
        "local": [("資料夾", "local.view_source_folders", "db")],
        "eagle": [("資料夾", "eagle.list_all_eagle_folder", "eagle"), ("標籤", "eagle.list_eagle_tags", "eagle"),
                  ("智慧資料夾", "eagle.list_eagle_smart_folders", "eagle"), ("串流", "eagle.eagle_stream", "eagle")],
        "bookmarks": [("書籤資料夾", "chrome.view_chrome_root", "chrome"), ("YouTube", "chrome.view_chrome_youtube", "youtube")],
    }
    for source in sources:
        source["links"] = [{"label": label, "url": url_for(endpoint, mode="nsfw" if source["key"] == "local" else None)}
                           for label, endpoint, flag in source_links.get(source["key"], []) if flags.get(flag)]
    return render_template(
        "manage.html", title="管理收藏 · Flowinone", management="sources", sources=sources,
        management_return_url=_safe_browse_return(),
        **management_context(request_database(), facets),
    )


@bp.get("/library/")
def content_library():
    if request.headers.get("X-Flowinone-Fragment") == "management":
        return render_template("components/_management_nav.html", management=None)
    return collection_overview()


def _inventory_service():
    from src.flowinone.catalog.inventory import InventoryService
    from src.flowinone.catalog.eagle_library import EagleLibraryService
    database = request_database()
    flags = get_feature_flags()
    unavailable = []
    if not flags.get("eagle") or not EagleLibraryService(database).visibility()["allowed"]:
        unavailable.append("eagle")
    if not flags.get("chrome"):
        unavailable.append("bookmarks")
    return InventoryService(database, unavailable_sources=unavailable)


@bp.get("/library/overview/")
def collection_overview():
    from src.flowinone.catalog.eagle_library import EagleLibraryService
    from src.flowinone.config import CHROME_BOOKMARK_PATH
    from .ui import ITEM_TYPE_LABELS

    try:
        inventory = _inventory_service().overview(request.args)
    except ValueError as exc:
        abort(400, description=str(exc))
    primary = EagleLibraryService(request_database()).primary() or {}
    scopes = {
        "local": "；".join(dict.fromkeys(filter(None, (DB_route_external, DB_route_internal)))) or "尚未設定本機資料夾",
        "eagle": primary.get("path") or primary.get("name") or "既有 Eagle 索引；尚未固定主要資源庫",
        "bookmarks": CHROME_BOOKMARK_PATH or "尚未設定 Chrome 書籤檔",
        "resources": "手動加入、Chrome 及 JSON／HTML 匯入的網址",
    }
    for source in inventory["sources"]:
        source["scope"] = scopes[source["key"]]

    def inventory_url(**changes):
        return url_for("local.content_library", **{**inventory["filters"], "page": inventory["page"], **changes})

    return render_template("manage.html", title="收藏總覽 · Flowinone", management="overview",
                           inventory=inventory, inventory_url=inventory_url, item_type_labels=ITEM_TYPE_LABELS)


@bp.get("/library/items/<item_id>/")
def inventory_detail(item_id):
    from src.flowinone.catalog.bookmark_media import bookmark_media_links
    from src.flowinone.catalog.classification import ClassificationService
    from src.flowinone.catalog.inventory import SOURCE_LABELS, STATUS_LABELS
    from .browse_modes import current_mode
    from .ui import ITEM_TYPE_LABELS
    try:
        item = _inventory_service().get(item_id)
    except LookupError:
        abort(404)
    database = request_database()
    context = {"item": item, "source_labels": SOURCE_LABELS, "status_labels": STATUS_LABELS,
               "item_type_labels": ITEM_TYPE_LABELS,
               "fields": ClassificationService(database).settings()['fields']}
    if request.headers.get("X-Flowinone-Fragment") == "tags":
        return render_template("components/_classification_editor.html", drawer=True, **context)
    if not item['is_deleted']:
        context['bookmark_media_links'] = bookmark_media_links(
            CatalogService(database), item_id, current_mode(),
            return_to=safe_browse_return(request.args.get('return_to')),
        )
    if request.args.get("panel") == "1":
        return render_template("components/_inventory_detail.html", **context)
    return render_template("manage.html", management="inventory-detail", title=f"{item['title']} · 收藏紀錄", **context)


@bp.post("/library/batch/")
def inventory_batch():
    from src.flowinone.catalog.inventory_commands import ACTIONS, apply_inventory_action
    action = request.form.get("action", "")
    try:
        count = apply_inventory_action(request_database(), request.form.getlist("item_id"), action)
    except ValueError as exc:
        abort(400, description=str(exc))
    target = request.form.get("return_to", "")
    try:
        parsed = urlsplit(target)
        safe = not parsed.netloc and not parsed.scheme and "\\" not in target and not any(ord(char) < 32 for char in target) and parsed.path in {"/library/", "/library/overview/"}
    except ValueError:
        safe = False
    flash(f"已完成「{ACTIONS[action]}」：{count} 筆。只更新 Flowinone 的個人狀態。", "inventory")
    return redirect(target if safe else url_for("local.content_library"), code=303)


@bp.get("/route-guide/")
def route_guide():
    from .route_guide import build_route_guide

    return render_template(
        "manage.html", title="頁面測試導覽 · Flowinone", management="routes",
        route_groups=build_route_guide(request_database()),
    )


@bp.post("/open_path/")
def open_filesystem_path():
    raw_path = request.form.get("path")
    if not raw_path:
        abort(400)
    decoded_path = os.path.abspath(unquote(raw_path))
    if not os.path.exists(decoded_path):
        abort(404)
    if not path_is_within_roots(decoded_path, [DB_route_external, DB_route_internal]):
        from src.file_handler.eagle_integration import _get_eagle_library_path
        try:
            eagle_root = Path(_get_eagle_library_path()).expanduser().resolve()
            in_eagle = Path(decoded_path).resolve().is_relative_to(eagle_root)
        except (ExternalServiceError, OSError, RuntimeError, ValueError):
            in_eagle = False
        if not in_eagle:
            abort(403)
    target_directory = decoded_path if os.path.isdir(decoded_path) else os.path.dirname(decoded_path)
    if not target_directory:
        abort(404)
    try:
        _open_in_file_manager(target_directory)
    except Exception as exc:
        abort(500, description=f"Failed to open path: {exc}")
    return redirect(url_for("local.content_library"))


@bp.get("/both/<path:folder_path>/")
def view_both(folder_path: str):
    return _render_media_view(
        folder_path, request.args.get("src", "external")
    )


@bp.get("/grid/<path:folder_path>/")
def view_grid(folder_path: str):
    return _redirect_collection_view(folder_path, "grid")


@bp.get("/slide/<path:folder_path>/")
def view_slide(folder_path: str):
    return _redirect_collection_view(folder_path, "reader")


def _redirect_collection_view(folder_path: str, view: str):
    pairs = [(key, value) for key, value in request.args.items(multi=True) if key != "view"]
    pairs.append(("view", view))
    return redirect(url_for("local.view_both", folder_path=folder_path) + "?" + urlencode(pairs))


@bp.get("/folders/")
@require_feature("db")
def view_source_folders():
    try:
        metadata, data = get_all_folders_info(request.args.get("src", "external"))
    except AccessDenied:
        abort(403)
    except (FolderNotFound, MediaNotFound, BookmarkNotFound):
        abort(404)
    except ExternalServiceError as exc:
        return render_source_error(str(exc))
    metadata_dict, data_list = serialize_payload(metadata, data)
    return render_source_browse(metadata=metadata_dict, data=data_list)


@bp.post("/update_db")
@require_feature("db")
def update_item_db_route():
    try:
        from src.flowinone.catalog.sync import CatalogSyncService
        synced = CatalogSyncService(request_database()).refresh_sources(
            ("local",), refresh_local_index=True,
            local_base=request.form.get("base") or DB_route_external,
        )
        local = synced["local"]
        if local.get("status") == "failed" and not local["index"].get("errors"):
            raise RuntimeError(local.get("error") or "Catalog 同步失敗")
        result = {**local["index"], "catalog": {key: value for key, value in local.items() if key != "index"}}
    except FileNotFoundError:
        abort(404, description="指定的資料夾不存在，請確認 DB_route_external。")
    except Exception as exc:
        abort(500, description=f"更新 item DB 失敗: {exc}")
    if _wants_json():
        return jsonify(result)
    return render_template(
        "manage.html", management="result", title="Item DB 更新結果", result=result,
        result_fields={"seen": "掃描數量", "inserted": "新增", "skipped": "略過既有項目", "removed": "移除不存在的路徑"},
    )


@bp.post("/update_thumbnails")
@require_feature("db")
def update_thumbnails_route():
    force = request.form.get("force", "").lower() in {"1", "true", "yes", "y"}
    try:
        result = update_missing_thumbnails(
            request.form.get("base") or DB_route_external, force=force
        )
    except FileNotFoundError:
        abort(404, description="指定的資料夾不存在，請確認 DB_route_external。")
    except Exception as exc:
        abort(500, description=f"更新 thumbnails 失敗: {exc}")
    if _wants_json():
        return jsonify(result)
    return render_template(
        "manage.html", management="result",
        title="Thumbnails 更新結果",
        result=result,
        result_fields={"updated": "已更新", "pending": "未更新"},
        forced=force,
    )


@bp.post("/clear_thumbnails")
@require_feature("db")
def clear_thumbnails_route():
    try:
        result = clear_thumbnails(request.form.get("base"))
    except Exception as exc:
        abort(500, description=f"清除 thumbnails 失敗: {exc}")
    if _wants_json():
        return jsonify(result)
    return render_template(
        "manage.html", management="result", title="清除縮圖", result=result,
        result_fields={"cleared": "清除筆數"},
    )


@bp.get("/item_db")
@require_feature("db")
def view_item_db():
    try:
        limit = int(request.args.get("limit", 200))
        offset = int(request.args.get("offset", 0))
    except ValueError:
        abort(400, description="limit/offset 需為數字")
    try:
        payload = fetch_items(limit=limit, offset=offset)
    except Exception as exc:
        abort(500, description=f"讀取 item DB 失敗: {exc}")
    selected_tag = request.args.get("tag", "").strip()
    if selected_tag:
        payload["items"] = [
            item
            for item in payload.get("items", [])
            if selected_tag in (item.get("tags") or [])
        ]
    item_cards = [
        content_card_from_db_item(item, why="本機資料庫", lane="local")
        for item in payload.get("items", [])
    ]
    if _wants_json():
        return jsonify(payload)
    db_rows = [
        {"item": item, "card": card}
        for item, card in zip(payload.get("items", []), item_cards)
    ]
    available_count = sum(card.get("is_available") for card in item_cards)
    return render_template(
        "manage.html", management="index",
        title="Item DB",
        payload=payload,
        items=payload.get("items", []),
        item_cards=item_cards,
        db_rows=db_rows,
        available_count=available_count,
        stale_count=len(item_cards) - available_count,
        selected_tag=selected_tag,
    )


def _safe_browse_return():
    value = request.args.get("return_to", "")
    return value if value.startswith("/navigator/") and "\\" not in value else None


def _wants_json() -> bool:
    return (
        request.args.get("format") == "json"
        or request.accept_mimetypes.best == "application/json"
    )


def register_commands(app) -> None:
    @app.cli.command("sidecars-audit")
    @click.argument("root", type=click.Path(path_type=Path, exists=True, file_okay=False))
    def sidecars_audit(root: Path):
        click.echo(json.dumps(SidecarService().audit(root), ensure_ascii=False, indent=2))

    @app.cli.command("sidecars-export")
    @click.argument("root", type=click.Path(path_type=Path, exists=True, file_okay=False))
    @click.option("--apply", is_flag=True, help="Write manifests; default is dry-run.")
    @click.option("--overwrite", is_flag=True, help="Replace a differing existing manifest.")
    def sidecars_export(root: Path, apply: bool, overwrite: bool):
        click.echo(
            json.dumps(
                SidecarService().export(root, dry_run=not apply, overwrite=overwrite),
                ensure_ascii=False,
                indent=2,
            )
        )

    @app.cli.command("sidecars-import")
    @click.argument("root", type=click.Path(path_type=Path, exists=True, file_okay=False))
    @click.option("--apply", is_flag=True, help="Update the local index; default is dry-run.")
    def sidecars_import(root: Path, apply: bool):
        click.echo(
            json.dumps(
                SidecarService().import_(root, dry_run=not apply),
                ensure_ascii=False,
                indent=2,
            )
        )
