"""Conservative browse categories; source types and stored records stay intact.

Only content URL patterns qualify, never a site's home, search or topic page.
The same patterns drive SQL filtering (before pagination) and card labels.
"""

import re
from functools import lru_cache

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


def media_category_sql(*, reviewed=False):
    """Share card rules; Catalog queries include decisions with reviewed=True.

    The default also supports standalone URL-rule checks without Catalog tables.
    """
    cases = ["WHEN i.item_type='image' THEN 'image'", "WHEN i.item_type='video' THEN 'video'",
             "WHEN i.item_type IN ('album','comic','manga','image_gallery') THEN 'album'"]
    if reviewed:
        override = media_override_sql()
        cases.append(f"WHEN {override} IS NOT NULL THEN {override}")
    for category, patterns in _category_patterns():
        matches = " OR ".join("lower(i.original_url) LIKE '" + pattern.replace("'", "''") + "' ESCAPE '\\'" for pattern in patterns)
        if matches:
            cases.append(f"WHEN ({matches}) THEN '{category}'")
    return "CASE " + " ".join(cases) + " ELSE 'page' END"
