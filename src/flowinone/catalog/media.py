"""Resolve browse media categories for indexed and unindexed records."""

import re
from functools import lru_cache
from hashlib import sha256

from sqlalchemy import text

from src.file_handler.thumbnails.extensions import local_media_url_rules

MEDIA_LABELS = {"": "全部", "video": "影片", "image": "圖片", "album": "漫畫／圖集", "page": "網頁／其他"}
URL_RULES = {
    "video": (
        ("youtube.com", "/watch?v=_%"), ("www.youtube.com", "/watch?v=_%"),
        ("youtube.com", "/watch?%&v=_%"), ("www.youtube.com", "/watch?%&v=_%"),
        ("youtube.com", "/shorts/%"), ("www.youtube.com", "/shorts/%"),
        ("youtu.be", "/_%"),
    ),
}


def _category_patterns():
    local_rules = local_media_url_rules()
    for category in ("video", "image", "album"):
        rules = (*URL_RULES.get(category, ()), *local_rules.get(category, ()))
        yield category, tuple(f"{scheme}://{host}{path}" for host, path in rules for scheme in ("https", "http"))


def escape_media_url_path(path):
    """Treat a verified URL path/query literally in the existing LIKE rules."""
    return str(path).replace('\\', '\\\\').replace('%', r'\%').replace('_', r'\_')


@lru_cache(maxsize=1024)
def _like_pattern(pattern):
    parts = []
    index = 0
    while index < len(pattern):
        char = pattern[index]
        if char == '\\':
            index += 1
            if index == len(pattern):
                return re.compile(r'(?!)')
            parts.append(re.escape(pattern[index]))
        else:
            parts.append('.*' if char == '%' else '.' if char == '_' else re.escape(char))
        index += 1
    return re.compile(''.join(parts), re.DOTALL)


def media_category(item_type, url="", override=None):
    kind = str(item_type or "").lower()
    if kind in {"image", "video"}:
        return kind
    if kind in {"album", "comic", "manga", "image_gallery"}:
        return "album"
    if override in {'video', 'album', 'page'}:
        return override
    for category, patterns in _category_patterns():
        for pattern in patterns:
            if _like_pattern(pattern).fullmatch(str(url or "").lower()):
                return category
    return "page"


def media_override_sql():
    """A decision applies only to the same saved item's original URL."""
    return "(SELECT r.decision FROM catalog_media_reviews r WHERE r.catalog_item_id=i.id AND r.original_url=i.original_url)"


def _classification_sql(patterns, *, reviewed):
    cases = ["WHEN i.item_type='image' THEN 'image'", "WHEN i.item_type='video' THEN 'video'",
             "WHEN i.item_type IN ('album','comic','manga','image_gallery') THEN 'album'"]
    if reviewed:
        override = media_override_sql()
        cases.append(f"WHEN {override} IS NOT NULL THEN {override}")
    for category, category_patterns in patterns:
        matches = " OR ".join("lower(i.original_url) LIKE '" + pattern.replace("'", "''") + "' ESCAPE '\\'" for pattern in category_patterns)
        if matches:
            cases.append(f"WHEN ({matches}) THEN '{category}'")
    return "CASE " + " ".join(cases) + " ELSE 'page' END"


def media_category_sql(*, reviewed=False):
    """Use the saved category in Catalog queries and evaluate standalone URLs directly."""
    if reviewed:
        return 'i.media_category'
    return _classification_sql(_category_patterns(), reviewed=False)


@lru_cache(maxsize=8)
def _write_policy(patterns):
    expression = _classification_sql(patterns, reviewed=True)
    return expression, sha256(expression.encode()).hexdigest()


def media_classification_sql():
    """Write-time classifier, including any applicable manual decision."""
    return _write_policy(tuple(_category_patterns()))[0]


def refresh_media_categories(conn):
    """Publish effective categories in the same transaction as their inputs."""
    expression, signature = _write_policy(tuple(_category_patterns()))
    previous = conn.exec_driver_sql(
        "SELECT json_extract(metadata_json,'$.signature') FROM runtime_state WHERE component='catalog_media_policy'"
    ).scalar()
    policy_changed = previous != signature
    if not policy_changed and not conn.exec_driver_sql('SELECT 1 FROM catalog_media_dirty LIMIT 1').scalar():
        return False

    scope = '' if policy_changed else 'WHERE i.id IN (SELECT item_id FROM catalog_media_dirty)'
    conn.exec_driver_sql(f'''WITH classified AS MATERIALIZED (
        SELECT i.id, ({expression}) AS category FROM catalog_items i {scope}
    )
    UPDATE catalog_items AS item SET media_category=classified.category
    FROM classified WHERE item.id=classified.id AND item.media_category<>classified.category''')
    changed = bool(conn.exec_driver_sql('SELECT changes()').scalar())
    conn.exec_driver_sql('DELETE FROM catalog_media_dirty')
    if policy_changed:
        conn.execute(text("""INSERT INTO runtime_state(component,heartbeat_at,metadata_json)
            VALUES('catalog_media_policy',strftime('%Y-%m-%dT%H:%M:%fZ','now'),json_object('signature',:signature))
            ON CONFLICT(component) DO UPDATE SET
            heartbeat_at=excluded.heartbeat_at,metadata_json=excluded.metadata_json"""),
            {'signature': signature})
    return changed or policy_changed
