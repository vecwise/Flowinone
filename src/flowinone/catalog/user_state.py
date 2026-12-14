"""Transaction-local personal state and event writes shared by every surface."""
from contextlib import contextmanager
import json

from sqlalchemy import text

from src.flowinone.resource_library.models import new_id


def write_user_action(conn, item_id, action, *, now, value=None, session_id=None, metadata=None):
    """Caller validates eligibility and owns the transaction and invalidation."""
    params = {"item": item_id, "now": now}
    if action in {"archive", "restore"}:
        if action == "archive":
            conn.execute(text("INSERT INTO catalog_bookmark_archives(catalog_item_id,archived_at) VALUES(:item,:now) ON CONFLICT(catalog_item_id) DO NOTHING"), params)
        else:
            conn.execute(text("DELETE FROM catalog_bookmark_archives WHERE catalog_item_id=:item"), params)
    else:
        conn.execute(text("INSERT OR IGNORE INTO item_user_state(catalog_item_id,updated_at) VALUES(:item,:now)"), params)
        if action in {"open", "view"}:
            conn.execute(text("UPDATE item_user_state SET open_count=open_count+1,last_viewed_at=:now,updated_at=:now WHERE catalog_item_id=:item"), params)
        elif action in {"favorite", "unfavorite", "hide", "unhide"}:
            field = "favorite" if action in {"favorite", "unfavorite"} else "hidden"
            conn.execute(text(f"UPDATE item_user_state SET {field}=:value,updated_at=:now WHERE catalog_item_id=:item"),
                         {**params, "value": int(action in {"favorite", "hide"})})
        else:
            raise ValueError("不支援的 Catalog event")
    event = {"archive": "archive_bookmark", "restore": "restore_bookmark"}.get(action, action)
    conn.execute(text("INSERT INTO catalog_events(id,catalog_item_id,event_type,event_value,session_id,metadata_json,created_at) VALUES(:id,:item,:type,:value,:session,:metadata,:now)"),
                 {**params, "id": new_id(), "type": event, "value": value, "session": session_id,
                  "metadata": json.dumps(metadata or {}, ensure_ascii=False)})


@contextmanager
def user_state_transaction(database, *, activity_only=False):
    """Commit personal changes and their browse revision together."""
    from .browse import CatalogService
    with database.write_transaction() as conn:
        yield conn
        CatalogService.mark_browse_data_changed(database, connection=conn, activity_only=activity_only)
