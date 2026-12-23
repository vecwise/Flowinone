"""Read-only examples for the HTML route directory; never run maintenance jobs."""

import json
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from flask import current_app, url_for
from sqlalchemy import text

from src.eagle_api.client import default_client as eagle_client
from src.flowinone import config
from src.flowinone.catalog.bookmark_archive import origin_archive_sql
from src.flowinone.catalog.browse import CatalogService
from src.flowinone.catalog.media import media_category_sql
from src.flowinone.catalog.query import CatalogQuery

from .browse_modes import current_mode
from .browse_sources import current_sources
from .common import get_feature_flags


def _examples(database, flags):
    examples = {}
    sources = [source for source in current_sources() if source != 'eagle' or flags.get('eagle')]
    mode = current_mode()
    catalog = CatalogService(database, eagle_allowed=None if "eagle" in sources else False)
    with database.engine.connect() as connection:
        inventory_id = connection.execute(text("SELECT i.id FROM catalog_items i WHERE EXISTS(SELECT 1 FROM catalog_origins o WHERE o.catalog_item_id=i.id) LIMIT 1")).scalar()
        if inventory_id:
            examples["inventory_item"] = {"item_id": inventory_id}
        manual = connection.execute(text(
            'SELECT id FROM manual_collections WHERE mode=:mode ORDER BY created_at LIMIT 1'
        ), {'mode': mode}).scalar()
        if manual:
            examples['manual_collection'] = {'key': f'dir-manual-{mode}-{manual}', 'mode': mode, 'source': sources}
        if 'eagle' in sources and catalog._eagle_allowed():
            examples['face_scope'] = {'source': 'eagle', 'mode': mode}
            from ..catalog.aliases import AliasMap
            from ..catalog.directories import _links
            sql, params = catalog.membership_query(CatalogQuery.create(mode=mode, sources=('eagle',)))
            visible = set(connection.execute(text(sql), params).scalars())
            for ref, _, item in _links(connection, 'people', mode, AliasMap(connection)):
                if item in visible:
                    examples['person'] = dict(key=f'dir-people-{mode}-{ref}', mode=mode, source='eagle')
                    break
        topic_key = connection.execute(text(
            'SELECT id FROM catalog_topic_collections ORDER BY id LIMIT 1'
        )).scalar()
        if topic_key:
            examples['topic_collection'] = {'key': topic_key}
        album = connection.execute(text(f"""
            SELECT i.id, i.browse_mode FROM catalog_items i LEFT JOIN item_user_state us ON us.catalog_item_id=i.id
            WHERE i.is_deleted=0 AND COALESCE(us.hidden,0)=0 AND ({media_category_sql(reviewed=True)})='album'
              AND EXISTS (
                SELECT 1 FROM catalog_origins o WHERE o.catalog_item_id=i.id AND o.stale=0
                AND o.source_kind IN (SELECT value FROM json_each(:album_sources))
                AND {origin_archive_sql('o')})
            ORDER BY i.browse_mode=:preferred DESC LIMIT 1
        """), {'preferred': mode, 'album_sources': json.dumps(sources)}).first()
        if album:
            examples["album"] = {"item_id": album.id, "mode": album.browse_mode}
        if sources:
            query = CatalogQuery.create(channel="video", sources=sources)
            membership, params = catalog.membership_query(query)
            video = connection.execute(text(f"""
                SELECT i.id, i.browse_mode FROM ({membership}) visible JOIN catalog_items i ON i.id=visible.id
                ORDER BY i.browse_mode=:preferred DESC LIMIT 1
            """), {**params, "preferred": mode}).first()
            if video:
                examples["video"] = {"item_id": video.id, "mode": video.browse_mode}
        for source in ("local", "eagle"):
            for kind in ("image", "video"):
                rows = connection.execute(text(
                    "SELECT i.id,o.source_key,o.source_path,o.detail_uri,i.browse_mode FROM catalog_origins o "
                    "JOIN catalog_items i ON i.id=o.catalog_item_id "
                    "WHERE o.source_kind=:source AND i.item_type=:kind "
                    "AND o.stale=0 AND i.is_deleted=0 "
                    "AND NOT EXISTS (SELECT 1 FROM item_user_state us WHERE us.catalog_item_id=i.id AND us.hidden=1) "
                    "ORDER BY o.last_seen_at DESC LIMIT 20"
                ), {"source": source, "kind": kind}).mappings()
                for row in rows:
                    context = {"mode": row["browse_mode"]} if row["browse_mode"] == "nsfw" else {}
                    if source == "eagle":
                        if source not in sources or not catalog._eagle_allowed():
                            break
                        if kind == "image":
                            examples.setdefault("image", {"item_id": row["id"], "source": source, **context})
                        examples[f"eagle_{kind}"] = {"item_id": row["source_key"], **context}
                        break
                    target = urlsplit(row["detail_uri"] or "")
                    src = parse_qs(target.query).get("src", ["external"])[0]
                    root = config.DB_route_internal if src == "internal" else config.DB_route_external
                    relative = row["source_path"] or unquote(target.path).removeprefix(f"/{kind}/")
                    if not root or not relative or src not in {"external", "internal"}:
                        continue
                    base = Path(root).expanduser().resolve()
                    candidate = (base / relative).resolve()
                    if not candidate.is_relative_to(base) or not candidate.is_file():
                        continue
                    if kind == "image" and source in sources and row["source_path"]:
                        examples.setdefault("image", {"item_id": row["id"], "source": source, **context})
                    relative = candidate.relative_to(base).as_posix()
                    examples[f"local_{kind}"] = {f"{kind}_path": relative, "src": src, **context}
                    if candidate.parent != base:
                        examples.setdefault("local_folder", {
                            "folder_path": candidate.parent.relative_to(base).as_posix(), "src": src, **context,
                        })
                    break
        resource_id = connection.execute(text(
            "SELECT id FROM resources ORDER BY updated_at DESC LIMIT 1"
        )).scalar()
        if resource_id:
            examples["resource"] = {"resource_id": resource_id}

    # Inventory also contains removed records and non-media entries.
    for kind in ("video", "image", "album"):
        if kind in examples:
            examples["resume"] = examples[kind]
            break

    if "local_folder" not in examples:
        for src, root in (("external", config.DB_route_external), ("internal", config.DB_route_internal)):
            if not root:
                continue
            try:
                folder = next((path for path in Path(root).expanduser().iterdir()
                               if not path.name.startswith(".") and path.is_dir()), None)
            except OSError:
                continue
            if folder:
                examples["local_folder"] = {"folder_path": folder.name, "src": src, "mode": "nsfw"}
                break

    saved = catalog.list_saved_searches(limit=1)
    if saved:
        examples["saved_view"] = {"saved_search_id": saved[0]["id"]}
    if flags.get("eagle"):
        # Request only metadata, not the source gallery (which loads every folder's thumbnail).
        response = eagle_client.library_info()
        folders = (response.get("data") or {}).get("folders", []) if response.get("status") == "success" else []
        if folders:
            examples["eagle_folder"] = {"eagle_folder_id": folders[0]["id"]}
        response = eagle_client.get_smart_folders(limit=1)
        envelope = (response.get("data") or {}) if response.get("status") == "success" else {}
        smart_folders = envelope.get("data", []) if isinstance(envelope, dict) else envelope
        if smart_folders:
            examples["eagle_smart_folder"] = {"smart_folder_id": smart_folders[0]["id"]}
    return examples


def build_route_guide(database):
    flags = get_feature_flags()
    examples = _examples(database, flags)
    rules = {rule.endpoint: rule.rule for rule in current_app.url_map.iter_rules()}

    def entry(endpoint, label, template, *, sample=None, feature=None, values=None,
              note="", fallback="local.content_library", fallback_values=None, method="GET", route=None):
        params = examples.get(sample) if sample else (values or {})
        available = not feature or flags.get(feature)
        status = "可測試" if available else "來源未就緒"
        if not available:
            note = {"eagle": "先開啟 Eagle 並載入素材庫；未連線時此路由回 404。",
                    "chrome": "先設定可讀取的 Chrome 書籤檔。",
                    "youtube": "先設定可讀取的 Chrome 書籤檔。",
                    "db": "本機索引尚未就緒，先到管理收藏同步。"}[feature]
        if params is None:
            status = "缺少樣本" if available else status
            note = note or "目前沒有可用樣本，請先到來源頁新增或選取項目。"
        link = url_for(endpoint, **params) if available and params is not None else None
        links = [{"label": "開啟測試", "url": link}] if link else []
        if not link:
            links.append({"label": "前往準備資料", "url": url_for(fallback, **(fallback_values or {}))})
        if method == "POST":
            status = "需提交表單" if available else status
            links = [{"label": "前往操作頁", "url": url_for("local.source_management") + ("#local-maintenance" if available else "")}]
        return {"endpoint": endpoint, "label": label, "route": route or rules[endpoint],
                "method": method, "template": template, "status": status,
                "note": note, "links": links}

    browse = [
        entry("catalog.navigator_page", "我的收藏", "browse.html", values={"scope": "all"}),
        entry("local.view_source_folders", "本機資料夾總覽", "browse.html", feature="db", values={"mode": "nsfw"}),
        entry("local.view_both", "本機資料夾內容", "browse.html", sample="local_folder"),
        entry("chrome.view_chrome_folder", "Chrome 書籤資料夾", "browse.html", feature="chrome", values={"folder_path": "bookmark_bar"}),
        entry("chrome.view_chrome_youtube", "Chrome YouTube 書籤", "browse.html", feature="youtube"),
        entry("eagle.list_all_eagle_folder", "Eagle 資料夾總覽", "browse.html", feature="eagle"),
        entry("eagle.view_eagle_folder", "Eagle 資料夾內容", "browse.html", feature="eagle", sample="eagle_folder"),
        entry("eagle.list_eagle_tags", "Eagle 標籤總覽", "browse.html", feature="eagle"),
        entry("eagle.view_images_by_tag", "Eagle 標籤內容", "browse.html", feature="eagle", values={"target_tag": "design"}, note="以 design 測試；沒有此標籤時顯示空結果。"),
        entry("eagle.list_eagle_smart_folders", "Eagle 智慧資料夾總覽", "browse.html", feature="eagle"),
        entry("eagle.view_eagle_smart_folder", "Eagle 智慧資料夾內容", "browse.html", feature="eagle", sample="eagle_smart_folder"),
        entry("eagle.eagle_stream", "Eagle 串流", "browse.html", feature="eagle"),
        entry("eagle.search_eagle", "Eagle 專屬搜尋", "browse.html", feature="eagle", values={"query": "design"}),
    ]
    browse[0]["links"] = [{"label": label, "url": url_for("catalog.navigator_page", scope="all", view=view)}
                           for label, view in (("視覺模式", "grid"), ("閱讀模式", "list"))]
    from src.flowinone.catalog.channels import CHANNEL_LABELS
    browse.extend(entry('catalog.navigator_page', label + '專區', 'browse.html', values={'channel': channel},
                        note='搜尋、探索、推薦與清除篩選保有專區，沿用目前模式與來源。')
                  for channel, label in CHANNEL_LABELS.items())
    browse.extend([
        entry('catalog.collection_home', 'Collection 首頁', 'collection_home.html'),
        entry('catalog.directory_page', '人物與作品目錄', 'directory.html', values={'kind': 'people'}),
        entry('catalog.person_suggestions', '人物作品待確認', 'person_suggestions.html', sample='person',
              feature='eagle', fallback='catalog.directory_page', fallback_values={'kind': 'people'}),
        entry('catalog.directory_edit', '整理集合與封面', 'directory_edit.html', sample='manual_collection',
              fallback='catalog.directory_page', fallback_values={'kind': 'manual'}),
        entry('catalog.collection_directory', '全部主題集合', 'collection_home.html'),
        entry('catalog.collection_entry', '履歷與求職 Collection', '→ browse.html', values={'collection_key': 'career'}),
    ])
    detail = [
        entry('catalog.reading_resume', '從作品進度續看', '→ album_detail.html / detail.html / video_watch.html',
              sample='resume', fallback='catalog.navigator_page'),
        entry("catalog.video_watch", "影片播放", "video_watch.html", sample="video",
              fallback="catalog.navigator_page", fallback_values={"channel": "video"}),
        entry('catalog.album_page', '圖集詳情與閱讀', 'album_detail.html', sample='album', fallback='catalog.navigator_page'),
        entry("catalog.identities", "確認人物", "identities.html", sample="person",
              feature="eagle", fallback="catalog.directory_page", fallback_values={"kind": "people"}),
        entry("catalog.face_conflicts", "身分衝突", "face_conflicts.html", feature="eagle", sample="face_scope"),
        entry("catalog.faces", "人臉分群", "faces.html", feature="eagle"),
        entry("catalog.image_reader", "圖片閱讀", "detail.html", sample="image", fallback="catalog.navigator_page"),
        entry("media.view_image", "本機圖片詳情", "detail.html", sample="local_image"),
        entry("media.view_video", "本機影片觀看", "video_watch.html", sample="local_video"),
        entry("eagle.view_eagle_image", "Eagle 圖片詳情", "detail.html", sample="eagle_image", feature="eagle"),
        entry("eagle.view_eagle_video", "Eagle 影片觀看", "video_watch.html", sample="eagle_video", feature="eagle"),
        entry("resource_library.resource_detail", "Resource 摘要與全文", "detail.html", sample="resource", fallback="resource_library.resource_index"),
        entry("resource_library.resource_versions", "Resource 內容版本與差異", "detail.html", sample="resource", fallback="resource_library.resource_index"),
    ]
    manage = [
        entry("local.content_library", "收藏總覽", "manage.html"),
        entry("local.collection_overview", "收藏總覽相容入口", "manage.html"),
        entry("local.inventory_detail", "收藏來源紀錄", "manage.html", values=None,
              sample="inventory_item"),
        entry("local.source_management", "來源與同步", "manage.html"),
        entry('catalog.classification_settings', '分類欄位與網站對應', 'manage.html'),
        entry('catalog.navigation_settings', '導覽列設定', 'manage.html'),
        entry('catalog.mode_settings', '來源分類規則', 'manage.html'),
        entry('catalog.preference_settings', '偏好管理', 'manage.html'),
        entry('catalog.media_review', '媒體待確認', 'manage.html'),
        entry("catalog.album_credit_review", "圖集署名待確認", "manage.html"),
        entry('catalog.series_preview', '同系列候選', 'manage.html'),
        entry('catalog.collection_settings', '自訂智慧 Collections', 'manage.html'),
        entry('catalog.topic_collection_members', '整理自動主題 Collection', 'manage.html',
              sample='topic_collection', fallback='catalog.collection_settings'),
        entry('catalog.home_collection_settings', '首頁集合整理與恢復', 'manage.html'),
        entry('catalog.home_collection_options', '集合封面與順序', 'manage.html', values={'key': 'career'}),
        entry('catalog.collection_editor', '建立智慧 Collection', 'manage.html'),
        entry("resource_library.resource_index", "新增與匯入", "manage.html"),
        entry("local.view_item_db", "本機索引", "manage.html", feature="db"),
        entry("local.route_guide", "頁面測試導覽（本頁）", "manage.html"),
        entry("catalog.duplicate_review_page", "重複圖片檢閱", "manage.html"),
    ]
    legacy = [
        entry("local.index", "首頁轉址", "→ collection_home.html", note="轉到 /home/，只列 Collection 入口。"),
        entry("chrome.view_chrome_root", "Chrome 根入口", "→ browse.html", feature="chrome", note="轉到 Chrome 書籤列。"),
        entry("local.view_grid", "舊 Grid 入口", "→ browse.html", sample="local_folder", note="轉到 /both/，使用視覺模式。"),
        entry("local.view_slide", "舊 Slide 入口", "→ browse.html", sample="local_folder", note="轉到 /both/，使用閱讀模式。"),
        entry("catalog.navigator_saved_view", "已儲存的常用條件", "→ browse.html", sample="saved_view", fallback="catalog.navigator_page",
              note="先在我的收藏 → 結果右上 ⋯，儲存一個常用條件。" if "saved_view" not in examples else "轉到對應的收藏條件。"),
        entry("catalog.navigator_page", "舊素材範圍", "browse.html", values={"scope": "gallery"}, note="與收藏共用路由，只包含本機、Eagle 與書籤。"),
    ]
    debug_enabled = "debug.debug_print" in rules
    legacy.append({"endpoint": "debug.debug_print", "label": "Debug 測試頁", "route": "/debug/",
                   "method": "GET", "template": "test_arg.html", "status": "可測試" if debug_enabled else "未啟用",
                   "note": "僅在 FLOWINONE_DEV_TOOLS 啟用時註冊；一般設定回 404。",
                   "links": [{"label": "開啟測試" if debug_enabled else "測試 404", "url": "/debug/"}]})
    operations = [entry(endpoint, label, "manage.html", method="POST", feature="db", note=f"在本機維護點「{button}」；會實際執行維護。")
                  for endpoint, label, button in (
                      ("local.update_item_db_route", "更新索引結果", "同步本機索引"),
                      ("local.update_thumbnails_route", "補縮圖結果", "補齊縮圖"),
                      ("local.clear_thumbnails_route", "清除縮圖結果", "清除縮圖紀錄"),
                  )]
    return [
        {"id": "browse", "label": "瀏覽", "template": "browse.html", "rows": browse},
        {"id": "detail", "label": "詳情", "template": "detail.html", "rows": detail},
        {"id": "manage", "label": "管理", "template": "manage.html", "rows": manage},
        {"id": "legacy", "label": "轉址與特殊入口", "template": "依目標頁面", "rows": legacy},
        {"id": "operations", "label": "維護操作結果", "template": "manage.html", "rows": operations},
    ]
