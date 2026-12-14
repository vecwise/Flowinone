"""Review and publish credited models and comic creators from Eagle."""

from __future__ import annotations

import hashlib
import json
import re
import unicodedata
from collections import defaultdict

from sqlalchemy import text

from src.file_handler.eagle_integration import get_eagle_catalog_folders, get_eagle_catalog_source
from src.flowinone.identifiers import new_id, utc_now_text

from .album_credit_rules import change_rules, filename_credits
from .albums import album_source_key
from .classification import labelled_values
from .eagle_library import EagleLibraryService, source_signature

SCAN_COMPONENT = "album_credit_review"
PAGE_SIZE = 25
ROLES = {"model": "模特", "author": "漫畫作者"}
DECISIONS = {"pending": "待確認", "approved": "已確認待寫入", "skipped": "略過"}
REVIEW_STATES = {**DECISIONS, "published": "已寫入"}
_REVIEW_SCOPE = """FROM catalog_album_credit_reviews r JOIN catalog_items i ON i.id=r.album_id
    LEFT JOIN catalog_album_credit_publications p ON p.review_id=r.id
    WHERE r.library_signature=:library AND r.active=1 AND i.is_deleted=0 AND i.item_type='album'
      AND EXISTS (SELECT 1 FROM catalog_origins o WHERE o.catalog_item_id=i.id
        AND o.source_kind='eagle' AND o.stale=0
        AND o.source_key='folder:'||r.library_signature||':'||r.folder_id)"""
_MODEL_FIELDS = {"model", "models", "模特", "模特兒", "模特儿"}
_AUTHOR_FIELDS = {"author", "authors", "artist", "artists", "作者", "漫畫作者", "漫画作者",
                  "mangaka", "原作", "作畫", "作画", "原作者"}
_COMIC_FIELDS = {"mangaka", "漫畫作者", "漫画作者", "作畫", "作画"}
_COMIC_KINDS = {"manga", "comic", "comics", "doujinshi", "漫畫", "漫画", "同人誌"}
_PLACEHOLDERS = {"unknown", "anonymous", "uncredited", "none", "null", "n/a", "未署名", "不明", "無名", "匿名", "未知"}


def _label(value):
    return re.sub(r"[\s_-]+", "", unicodedata.normalize("NFKC", value).strip().casefold())


def _names(raw):
    values = re.split(r"[、，；;\n\r]", raw) if isinstance(raw, str) else raw
    for value in values if isinstance(values, list) else ():
        if not isinstance(value, str):
            continue
        name = unicodedata.normalize("NFC", value.strip())
        if (0 < len(name) <= 200 and name.casefold() not in _PLACEHOLDERS
                and any(char.isalpha() for char in name) and not any(ord(char) < 32 for char in name)
                and not re.search(r"https?://", name, re.I)):
            yield name


def note_credits(description):
    """Keep explicit role labels, with separate evidence for each credited name."""
    fields = labelled_values(description)
    local_fields = [
        (path, _label(path.rsplit(".", 1)[-1]), value)
        for path, value in fields.items()
        if "." not in path or (path.startswith("metadata.") and path.count(".") == 1)
    ]
    comic = any(
        label in _COMIC_FIELDS
        or (label in {"type", "kind", "format", "mediatype", "類型", "类型"} and
            isinstance(raw, str) and _label(raw) in _COMIC_KINDS)
        for _, label, raw in local_fields
    )
    candidates = defaultdict(list)
    for path, label, raw in local_fields:
        if comic and label in _AUTHOR_FIELDS:
            role = "author"
        elif not comic and label in _MODEL_FIELDS:
            role = "model"
        else:
            continue
        for name in dict.fromkeys(_names(raw)):
            candidates[role, name].append({"field": path, "value": raw})
    return candidates


def _encoded(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def active_scan(conn):
    raw = conn.execute(text("SELECT metadata_json FROM runtime_state WHERE component=:component"),
                       {"component": SCAN_COMPONENT}).scalar()
    return json.loads(raw) if raw else {}


def pending_count(conn):
    signature = active_scan(conn).get("library_signature")
    if not signature:
        return 0
    return conn.execute(text("SELECT count(*) " + _REVIEW_SCOPE +
                             " AND r.decision='pending' AND p.person_id IS NULL"),
                        {"library": signature}).scalar_one()


class AlbumCreditReviewService:
    def __init__(self, database):
        self.database = database

    def scan(self, *, rule_edit=None, rules_revision=None):
        library = EagleLibraryService(self.database)
        source = get_eagle_catalog_source(force=True)
        signature = library.require_source(source, require_pin=True)
        observed, folders = get_eagle_catalog_folders(detailed=True)
        if observed != signature:
            raise ValueError("Eagle 主要資源庫已變更，請重新掃描。")
        latest = get_eagle_catalog_source(force=True)
        if source_signature(latest) != signature or get_eagle_catalog_folders(detailed=True) != (observed, folders):
            raise ValueError("掃描期間的 Eagle 備註有變更，請重新掃描。")
        with self.database.write_transaction() as conn:
            conn.exec_driver_sql("BEGIN IMMEDIATE")
            library.require_source(latest, require_pin=True, conn=conn)
            previous = active_scan(conn)
            if previous.get("library_signature") != signature:
                previous = {}
            rules = previous.get("rules", [])
            revision = previous.get("rules_revision", "")
            if rule_edit:
                if rules_revision != revision:
                    raise ValueError("比對規則已更新，請重新整理。")
                updated = change_rules(rules, roles=ROLES, **rule_edit)
                if updated != rules:
                    rules, revision = updated, new_id()
            return _stage(conn, signature, folders, rules, revision)

    def page(self, *, role, decision, search, page):
        with self.database.engine.connect() as conn:
            stats = active_scan(conn)
            params = {"library": stats.get("library_signature", ""), "role": role, "decision": decision,
                      "search": search, "size": PAGE_SIZE}
            filters = """ AND (:role='' OR r.role=:role)
                AND (:decision='' OR CASE WHEN p.person_id IS NOT NULL THEN 'published'
                    ELSE r.decision END=:decision)
                AND (:search='' OR instr(flowinone_label(i.title),flowinone_label(:search))>0
                  OR instr(flowinone_label(r.credited_name),flowinone_label(:search))>0
                  OR EXISTS (SELECT 1 FROM json_each(r.evidence_json) e
                     WHERE instr(flowinone_label(json_extract(e.value,'$.keyword')),flowinone_label(:search))>0
                        OR (json_type(e.value,'$.keyword')='text'
                            AND instr(flowinone_label(json_extract(e.value,'$.value')),flowinone_label(:search))>0)))"""
            count = conn.execute(text("SELECT count(*) " + _REVIEW_SCOPE + filters), params).scalar_one()
            pages = max(1, (count + PAGE_SIZE - 1) // PAGE_SIZE)
            page = min(page, pages)
            records = conn.execute(text("""SELECT r.*,i.title,i.browse_mode,p.person_id AS published_person_id,
                (SELECT display_name FROM people WHERE id=p.person_id) AS published_name """ + _REVIEW_SCOPE + filters +
                """ ORDER BY r.credited_name COLLATE NOCASE, i.title COLLATE NOCASE, r.id
                    LIMIT :size OFFSET :offset"""), {**params, "offset": (page - 1) * PAGE_SIZE}).mappings()
            rows = []
            for row in records:
                evidence = json.loads(row["evidence_json"])
                for entry in evidence:
                    if not isinstance(entry["value"], str):
                        entry["value"] = json.dumps(entry["value"], ensure_ascii=False)
                rows.append({**row, "evidence": evidence})
        return {"stats": stats, "rows": rows, "count": count, "page": page, "pages": pages}

    def save(self, selections):
        with self.database.write_transaction() as conn:
            conn.exec_driver_sql("BEGIN IMMEDIATE")
            signature = active_scan(conn).get("library_signature")
            changed = 0
            for record_id, revision, decision, choice in selections:
                if decision not in DECISIONS or len(choice) > 80 or any(ord(char) < 32 for char in choice):
                    raise ValueError("請選擇有效的判定，並將同人代號限制在 80 字內。")
                current = conn.execute(text("SELECT r.decision,r.person_choice,r.revision,p.person_id "
                                            + _REVIEW_SCOPE + " AND r.id=:id"),
                    {"id": record_id, "library": signature}).mappings().first()
                if current is None or current["revision"] != revision or current["person_id"]:
                    raise ValueError("候選已更新，請重新整理並核對。")
                if (current["decision"], current["person_choice"]) != (decision, choice):
                    conn.execute(text("""UPDATE catalog_album_credit_reviews SET
                        decision=:decision, person_choice=:choice, revision=:revision WHERE id=:id"""),
                        {"id": record_id, "decision": decision, "choice": choice, "revision": new_id()})
                    changed += 1
        return changed

    def publish(self, record_id, revision, choice):
        """Create or link a person only after a separate explicit approval action."""
        from .browse import CatalogService
        from .video_cast import cast_name

        library = EagleLibraryService(self.database)
        source = get_eagle_catalog_source(force=True)
        library.require_source(source, require_pin=True)
        signature, folders = get_eagle_catalog_folders(detailed=True)
        if source_signature(source) != signature or get_eagle_catalog_source(force=True) != source:
            raise ValueError("Eagle 資源庫在讀取期間已變更，請重新掃描。")
        with self.database.write_transaction() as conn:
            conn.exec_driver_sql("BEGIN IMMEDIATE")
            library.require_source(source, require_pin=True, conn=conn)
            scan = active_scan(conn)
            current = conn.execute(text("SELECT r.*, i.title, p.person_id " + _REVIEW_SCOPE + " AND r.id=:id"),
                                   {"id": record_id, "library": signature}).mappings().first()
            if current and current["person_id"]:
                return False
            if (not current or scan.get("library_signature") != signature or current["revision"] != revision
                    or current["decision"] != "approved" or current["folder_id"] not in folders):
                raise ValueError("候選已變更，請重新掃描並確認。")
            key = (current["role"], current["credited_name"])
            folder = folders[current["folder_id"]]
            evidence = note_credits(folder["description"]).get(key, [])
            album = {"id": current["album_id"], "folder_id": current["folder_id"], "title": current["title"]}
            filename = filename_credits(conn, [album], folders, scan.get("rules", []))
            evidence = evidence + filename.get(current["album_id"], {}).get(key, [])
            if _encoded(evidence) != current["evidence_json"]:
                raise ValueError("署名依據已變更，請重新掃描並確認。")

            now = utc_now_text()
            person = choice.strip()
            if person:
                if not conn.execute(text("""SELECT 1 FROM people
                    WHERE id=:id AND status='named' AND display_name IS NOT NULL"""), {"id": person}).scalar():
                    raise ValueError("找不到這個人物 ID。請輸入已命名人物的 ID，或留空建立人物。")
            else:
                person = new_id()
                conn.execute(text("""INSERT INTO people(id,display_name,status,created_at,updated_at)
                    VALUES(:id,:name,'named',:now,:now)"""),
                    {"id": person, "name": cast_name(current["credited_name"]), "now": now})
            conn.execute(text("""INSERT INTO item_people(catalog_item_id,person_id,source,created_at)
                VALUES(:album,:person,'user',:now) ON CONFLICT DO NOTHING"""),
                {"album": current["album_id"], "person": person, "now": now})
            conn.execute(text("""INSERT INTO catalog_album_credit_publications(review_id,person_id,evidence_json,created_at)
                VALUES (:record,:person,:evidence,:now)"""),
                {"record": record_id, "person": person, "evidence": current["evidence_json"], "now": now})
            CatalogService.mark_browse_data_changed(self.database, connection=conn)
            return True


def refresh_after_eagle_sync(conn, signature, folders):
    """Apply saved filename rules to the just-synchronized Eagle membership."""
    previous = active_scan(conn)
    if previous.get("library_signature") == signature and previous.get("rules"):
        _stage(conn, signature, folders, previous["rules"], previous["rules_revision"])


def _stage(conn, signature, folders, rules, rules_revision):
    albums = list(conn.execute(text("""SELECT i.id,i.title,o.source_key,
        json_extract(o.metadata_json,'$.folder_id') AS folder_id
        FROM catalog_origins o JOIN catalog_items i ON i.id=o.catalog_item_id
        WHERE o.source_kind='eagle' AND o.stale=0 AND i.is_deleted=0 AND i.item_type='album'
          AND o.source_key LIKE :prefix"""), {"prefix": f"folder:{signature}:%"}).mappings())
    for album in albums:
        folder_id = album["folder_id"]
        if folder_id not in folders or album["source_key"] != album_source_key(signature, folder_id):
            raise ValueError("Eagle 資料夾清單和 Flowinone 索引不同步，請先同步。")

    named = filename_credits(conn, albums, folders, rules)
    old = {row["id"]: row for row in conn.execute(text("""SELECT id,evidence_json,revision,decision,person_choice
        FROM catalog_album_credit_reviews WHERE library_signature=:library AND active=1"""),
        {"library": signature}).mappings()}
    candidates = []
    stats = {"library_signature": signature, "notes": 0, "with_credits": 0, "model": 0, "author": 0,
             "filename_hits": 0, "filename_only": 0, "rules": rules, "rules_revision": rules_revision}
    for album in albums:
        album_id, folder_id = album["id"], album["folder_id"]
        description = folders[folder_id]["description"]
        stats["notes"] += bool(description.strip())
        credits = note_credits(description) if description.strip() else {}
        for key, evidence in named.get(album_id, {}).items():
            stats["filename_hits"] += 1
            stats["filename_only"] += key not in credits
            credits.setdefault(key, []).extend(evidence)
        stats["with_credits"] += bool(credits)
        for (role, name), evidence in credits.items():
            stats[role] += 1
            record_id = hashlib.sha256(_encoded([signature, folder_id, role, name]).encode()).hexdigest()
            previous = old.pop(record_id, None)
            encoded = _encoded(evidence)
            revision, decision, person_choice = new_id(), "pending", ""
            if previous:
                if previous["evidence_json"] == encoded:
                    revision = previous["revision"]
                direct = [entry for entry in evidence if "keyword" not in entry]
                old_direct = [entry for entry in json.loads(previous["evidence_json"]) if "keyword" not in entry]
                if revision == previous["revision"] or (direct and direct == old_direct):
                    decision, person_choice = previous["decision"], previous["person_choice"]
            candidates.append({"id": record_id, "album": album_id, "library": signature, "folder": folder_id,
                               "role": role, "name": name, "evidence": encoded, "revision": revision,
                               "decision": decision, "person": person_choice})

    if old:
        conn.execute(text("UPDATE catalog_album_credit_reviews SET active=0 WHERE id=:id"),
                     [{"id": record_id} for record_id in old])
    if candidates:
        conn.execute(text("""INSERT INTO catalog_album_credit_reviews
            (id,album_id,library_signature,folder_id,role,credited_name,evidence_json,revision,decision,person_choice)
            VALUES (:id,:album,:library,:folder,:role,:name,:evidence,:revision,:decision,:person)
            ON CONFLICT(id) DO UPDATE SET album_id=excluded.album_id,active=1,
            evidence_json=excluded.evidence_json,revision=excluded.revision,decision=excluded.decision,
            person_choice=excluded.person_choice"""), candidates)
    conn.execute(text("""INSERT INTO runtime_state(component,heartbeat_at,metadata_json)
        VALUES (:component,:now,:stats) ON CONFLICT(component) DO UPDATE
        SET heartbeat_at=excluded.heartbeat_at,metadata_json=excluded.metadata_json"""),
                 {"component": SCAN_COMPONENT, "now": utc_now_text(), "stats": _encoded(stats)})
    return {key: value for key, value in stats.items() if key not in {"rules", "rules_revision"}}
