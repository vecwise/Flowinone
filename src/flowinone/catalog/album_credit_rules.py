"""User-owned literal name rules for Eagle album credit suggestions."""

from __future__ import annotations

import json
import unicodedata
from collections import defaultdict

from sqlalchemy import text

from src.flowinone.resource_library.models import new_id

from .video_cast import cast_name


def _match_text(value):
    return unicodedata.normalize("NFKC", value).casefold()


def change_rules(rules, *, action, rule_id, role, name, keywords, roles):
    """Return the edited rules. The caller commits them with their suggestions."""
    saved = {rule["id"]: rule for rule in rules}
    if action == "rescan":
        return rules
    if action == "delete" and rule_id in saved:
        del saved[rule_id]
        return list(saved.values())
    if action != "save" or (rule_id and rule_id not in saved) or role not in roles:
        raise ValueError("找不到要編輯的比對規則，請重新整理。")

    try:
        name = unicodedata.normalize("NFC", cast_name(name))
    except ValueError as exc:
        raise ValueError("請輸入 1–200 字的建議署名。") from exc
    if len(keywords) > 6000:
        raise ValueError("請填入 1–25 個比對字串。")
    patterns = {}
    for line in keywords.splitlines():
        pattern = line.strip()
        if not pattern:
            continue
        if len(pattern) > 200 or any(ord(char) < 32 for char in pattern):
            raise ValueError("每個比對字串最多 200 字，請一行填一個。")
        patterns.setdefault(_match_text(pattern), pattern)
    if not patterns or len(patterns) > 25:
        raise ValueError("請填入 1–25 個比對字串。")
    if not rule_id and len(saved) >= 100:
        raise ValueError("目前可保存最多 100 條比對規則。")
    for other in rules:
        if other["id"] == rule_id or other["role"] != role or _match_text(other["name"]) == _match_text(name):
            continue
        if any(_match_text(pattern) in patterns for pattern in other["patterns"]):
            raise ValueError("同一個比對字串已用於這個角色的另一個署名。")
    rule_id = rule_id or new_id()
    saved[rule_id] = {"id": rule_id, "role": role, "name": name, "patterns": list(patterns.values())}
    return list(saved.values())


def filename_credits(conn, albums, folders, rules):
    """Return one bounded set of evidence per album, role, name, and rule keyword."""
    if not rules or not albums:
        return {}
    terms = list(dict.fromkeys(
        (rule["role"], rule["name"], pattern, _match_text(pattern))
        for rule in rules for pattern in rule["patterns"]
    ))
    matches = defaultdict(dict)

    def match(album_id, label, name):
        if not name:
            return
        normalized = _match_text(name)
        for role, person, pattern, key in terms:
            if key not in normalized:
                continue
            evidence = matches[album_id].setdefault((role, person, label, pattern),
                {"field": label, "value": name, "keyword": pattern, "matches": 0})
            evidence["matches"] += 1

    by_id = {row["id"]: row for row in albums}
    for album_id, album in by_id.items():
        match(album_id, "圖集名稱", folders[album["folder_id"]].get("name") or album["title"])

    members = conn.execute(text("""SELECT am.album_id, m.title
        FROM catalog_album_members am JOIN catalog_items m ON m.id=am.member_id
        WHERE am.album_id IN (SELECT value FROM json_each(:albums))
        AND m.is_deleted=0 AND EXISTS (SELECT 1 FROM catalog_origins o
            WHERE o.catalog_item_id=m.id AND o.source_kind='eagle' AND o.stale=0)
        ORDER BY am.album_id,m.title,m.id"""), {"albums": json.dumps(list(by_id))})
    for album_id, title in members:
        match(album_id, "成員檔名", title)

    result = {}
    for album_id, evidence in matches.items():
        grouped = defaultdict(list)
        for (role, name, _, _), entry in sorted(evidence.items()):
            grouped[role, name].append(entry)
        result[album_id] = grouped
    return result
