"""Write confirmed cast to the currently indexed Eagle library."""

from sqlalchemy import text

import src.eagle_api as eagle
from src.file_handler.eagle_integration import get_eagle_catalog_source

from .eagle_library import EagleLibraryService
from .home_cache import build_lock
from .targets import BrowseTargetService
from .video_cast import cast_name, confirmed_cast, merge_cast_note


def _read_annotation(item_id: str) -> str:
    response = eagle.EAGLE_get_item_info(item_id)
    item = response.get("data")
    if response.get("status") != "success" or not isinstance(item, dict) or item.get("id") != item_id or item.get("isDeleted"):
        raise ValueError("找不到要更新的 Eagle 影片。")
    note = item.get("annotation")
    if note is None:
        return ""
    if not isinstance(note, str):
        raise ValueError("無法讀取 Eagle 原始備註。")
    return note


def export_eagle_cast(database, item_id: str) -> None:
    # Multiple edits may queue jobs. Each job reads the latest committed cast
    # while holding the same cross-process lock through the remote write.
    with build_lock(database, "eagle-cast", item_id):
        with database.engine.connect() as conn:
            origins = tuple(conn.execute(text("""SELECT o.source_key FROM catalog_origins o
                JOIN catalog_items i ON i.id=o.catalog_item_id
                WHERE i.id=:item AND i.item_type='video' AND i.is_deleted=0
                  AND o.source_kind='eagle' AND o.stale=0 ORDER BY o.source_key"""), {"item": item_id}).scalars())
            cast = confirmed_cast(conn, item_id)
        if not origins:
            return
        for actor in cast:
            cast_name(actor["name"])

        library = EagleLibraryService(database)
        expected = BrowseTargetService(database).eagle_library()

        def check_library():
            source = get_eagle_catalog_source(force=True)
            if library.require_source(source) != expected:
                raise ValueError("請先同步目前的 Eagle 資源庫。")

        for origin in origins:
            check_library()
            note = _read_annotation(origin)
            merged = merge_cast_note(note, cast)
            if merged == note:
                continue
            check_library()
            result = eagle.EAGLE_update_item_annotation(origin, merged)
            if result.get("status") != "success" or _read_annotation(origin) != merged:
                raise RuntimeError("Eagle 未能儲存演員備註。")
