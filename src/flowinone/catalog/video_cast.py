"""Confirmed video cast and its recoverable Eagle annotation copy."""

from __future__ import annotations

import json
import re

from sqlalchemy import text

from src.flowinone.resource_library.jobs import JobQueue
from src.flowinone.resource_library.models import new_id, utc_now_text

CAST_JOB = "catalog_eagle_cast"
CAST_MARKER = "\n\n[Flowinone Cast v1]\n"
_PERSON_ID = re.compile(r"[0-9a-f]{32}")


def cast_name(value: str) -> str:
    name = value.strip()
    if not name or len(name) > 200 or any(ord(char) < 32 for char in name):
        raise ValueError("請輸入 1–200 字的演員名稱。")
    return name


def split_cast_note(note: str) -> tuple[str, list[dict] | None]:
    """Read a valid managed suffix while preserving every byte of the original note."""
    original, marker, payload = note.rpartition(CAST_MARKER)
    if not marker:
        return note, None
    try:
        cast = json.loads(payload)
        if not isinstance(cast, list):
            return note, None
        ids = set()
        for actor in cast:
            if not isinstance(actor, dict) or set(actor) != {"id", "name"}:
                return note, None
            if not _PERSON_ID.fullmatch(actor["id"]) or actor["id"] in ids:
                return note, None
            if cast_name(actor["name"]) != actor["name"]:
                return note, None
            ids.add(actor["id"])
    except (ValueError, TypeError, AttributeError):
        return note, None
    return original, cast


def merge_cast_note(note: str, cast: list[dict]) -> str:
    original, previous = split_cast_note(note)
    if CAST_MARKER in note and previous is None:
        raise ValueError("Eagle 備註中的 Flowinone 演員區塊格式有誤。")
    if not cast:
        return original
    return original + CAST_MARKER + json.dumps(cast, ensure_ascii=False, separators=(",", ":"))


def restore_cast(conn, item_id: str, cast: list[dict]) -> None:
    """Rebuild confirmed links during the first sync of an Eagle origin."""
    if not cast:
        return
    now = utc_now_text()
    conn.execute(text("""INSERT INTO people(id,display_name,status,created_at,updated_at)
        VALUES(:id,:name,'named',:now,:now) ON CONFLICT(id) DO NOTHING"""),
        [{**actor, "now": now} for actor in cast])
    conn.execute(text("""INSERT INTO item_people(catalog_item_id,person_id,source,created_at)
        VALUES(:item,:person,'user',:now) ON CONFLICT DO NOTHING"""),
        [{"item": item_id, "person": actor["id"], "now": now} for actor in cast])


def confirmed_cast(conn, item_id: str) -> list[dict]:
    return [dict(row) for row in conn.execute(text("""SELECT p.id, p.display_name AS name
        FROM item_people ip JOIN people p ON p.id=ip.person_id
        WHERE ip.catalog_item_id=:item AND ip.source='user' AND p.status='named'
          AND p.display_name IS NOT NULL
        ORDER BY p.display_name COLLATE NOCASE, p.id"""), {"item": item_id}).mappings()]


def queue_cast_export(database, session, item_id: str) -> bool:
    """Queue only indexed Eagle videos and commit the job with the cast change."""
    has_origin = session.execute(text("""SELECT 1 FROM catalog_origins o
        JOIN catalog_items i ON i.id=o.catalog_item_id
        WHERE i.id=:item AND i.item_type='video' AND i.is_deleted=0
          AND o.source_kind='eagle' AND o.stale=0 LIMIT 1"""), {"item": item_id}).scalar()
    if has_origin:
        JobQueue(database).queue_in_session(
            session, CAST_JOB, resource_id=None, payload={"item_id": item_id},
            input_hash=f"{item_id}:{new_id()}", priority=10,
        )
    return bool(has_origin)


class VideoCastService:
    def __init__(self, database):
        self.database = database

    def details(self, item_id: str) -> dict:
        prefix = f"global:{CAST_JOB}:{item_id}:"
        with self.database.engine.connect() as conn:
            cast = confirmed_cast(conn, item_id)
            has_origin = conn.execute(text("""SELECT 1 FROM catalog_origins
                WHERE catalog_item_id=:item AND source_kind='eagle' AND stale=0 LIMIT 1"""),
                {"item": item_id}).scalar()
            status = conn.execute(text("""SELECT status FROM processing_jobs
                WHERE job_key >= :start AND job_key < :end
                ORDER BY rowid DESC LIMIT 1"""), {"start": prefix, "end": prefix + "~"}).scalar()
        return {"cast": cast, "eagle": bool(has_origin), "status": status}

    def choices(self, item_id: str, search: str, mode: str) -> list[dict]:
        from .modes import ModeService

        mode_clause, mode_params = ModeService(self.database).predicate(mode)
        with self.database.engine.connect() as conn:
            return [dict(row) for row in conn.execute(text(f"""SELECT p.id, p.display_name AS name,
                (SELECT i.title FROM item_people ip JOIN catalog_items i ON i.id=ip.catalog_item_id
                 WHERE ip.person_id=p.id AND ip.source='user' AND i.is_deleted=0 AND ({mode_clause})
                 ORDER BY ip.created_at DESC LIMIT 1) AS work
                FROM people p WHERE p.status='named' AND p.display_name IS NOT NULL
                  AND instr(flowinone_label(p.display_name), flowinone_label(:search)) >= 1
                  AND NOT EXISTS (SELECT 1 FROM item_people ip WHERE ip.person_id=p.id
                    AND ip.catalog_item_id=:item AND ip.source='user')
                ORDER BY p.display_name COLLATE NOCASE, p.id LIMIT 40"""),
                {"item": item_id, "search": search, **mode_params}).mappings()]

    def edit(self, item_id: str, action: str, *, person_id: str = "", name: str = "") -> bool:
        from .browse import CatalogService

        with self.database.session() as session:
            # The first query acquires the writer reservation before validation.
            session.connection().exec_driver_sql("BEGIN IMMEDIATE")
            if not session.execute(text("""SELECT 1 FROM catalog_items
                WHERE id=:item AND media_category='video' AND is_deleted=0"""), {"item": item_id}).scalar():
                raise LookupError(item_id)
            if action == "create":
                name = cast_name(name)
                person_id = new_id()
                now = utc_now_text()
                session.execute(text("""INSERT INTO people(id,display_name,status,created_at,updated_at)
                    VALUES(:id,:name,'named',:now,:now)"""), {"id": person_id, "name": name, "now": now})
            elif action == "add" and not session.execute(text("""SELECT 1 FROM people
                WHERE id=:id AND status='named' AND display_name IS NOT NULL"""), {"id": person_id}).scalar():
                raise ValueError("請選擇要加入的演員。")
            if action in {"create", "add"}:
                session.execute(text("""INSERT INTO item_people(catalog_item_id,person_id,source,created_at)
                    VALUES(:item,:person,'user',:now) ON CONFLICT DO NOTHING"""),
                    {"item": item_id, "person": person_id, "now": utc_now_text()})
            elif action == "remove":
                session.execute(text("""DELETE FROM item_people
                    WHERE catalog_item_id=:item AND person_id=:person AND source='user'"""),
                    {"item": item_id, "person": person_id})
            elif action != "retry":
                raise ValueError("無法辨識演員操作。")
            if action != "retry":
                CatalogService.mark_browse_data_changed(self.database, connection=session.connection())
            return queue_cast_export(self.database, session, item_id)
