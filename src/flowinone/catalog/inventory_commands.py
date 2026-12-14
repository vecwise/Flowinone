"""Atomic personal-state operations on a bounded inventory selection."""
from sqlalchemy import text

from src.flowinone.resource_library.models import utc_now_text
from .user_state import write_user_action, user_state_transaction

ACTIONS = {"favorite": "加入最愛", "unfavorite": "移除最愛", "hide": "隱藏收藏",
           "unhide": "取消隱藏", "archive": "封存 Chrome 書籤", "restore": "還原 Chrome 書籤"}


def apply_inventory_action(database, item_ids, action):
    """Validate the entire selection in the same transaction before any write."""
    if action not in ACTIONS:
        raise ValueError("不支援此批次操作。")
    if not item_ids or len(item_ids) > 50:
        raise ValueError("請選取 1 至 50 筆收藏。")
    ids = list(dict.fromkeys(item_ids))
    params = {f"id_{index}": value for index, value in enumerate(ids)}
    placeholders = ",".join(f":{key}" for key in params)
    now = utc_now_text()
    with user_state_transaction(database, activity_only=action in {"favorite", "unfavorite"}) as conn:
        # Acquire the SQLite writer reservation before validating; source sync
        # in another process must not change eligibility between read and write.
        conn.exec_driver_sql("BEGIN IMMEDIATE")
        rows = conn.execute(text(f"""SELECT i.id, i.is_deleted,
            EXISTS(SELECT 1 FROM catalog_origins o WHERE o.catalog_item_id=i.id AND o.source_kind='bookmarks' AND o.stale=0) can_archive
            FROM catalog_items i WHERE i.id IN ({placeholders})
            AND EXISTS(SELECT 1 FROM catalog_origins o WHERE o.catalog_item_id=i.id)"""), params).mappings().all()
        if len(rows) != len(ids):
            raise ValueError("選取的收藏已變更或不存在，請重新整理後再試。")
        if action in {"archive", "restore"} and any(not row["can_archive"] or row["is_deleted"] for row in rows):
            raise ValueError("封存與還原只適用於仍有 Chrome 書籤來源的收藏；本次操作未套用。")
        for item_id in ids:
            write_user_action(conn, item_id, action, now=now, metadata={"surface": "inventory"})
    return len(ids)
