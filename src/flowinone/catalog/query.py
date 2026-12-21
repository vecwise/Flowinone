"""Validated Catalog filter values and their stable query signatures."""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass
from datetime import date
from typing import Any

from .mode_compat import signature_payload
from .media import MEDIA_LABELS
from .channels import CHANNEL_LABELS, MEDIA_CHANNELS, MODE_CHANNELS
from .site_domains import site_domain_filter

COPY_STATUS_LABELS = {
    '': '不限',
    'missing_eagle': '尚未收錄至 Eagle',
    'eagle': '已收錄至 Eagle',
    'local_only': '僅下載至本機',
    'none': '本機與 Eagle 皆未收錄',
}

CATALOG_SOURCES = ("local", "eagle", "bookmarks", "resources")
# Membership inputs shared by saved searches and smart Collection filters.
# Mode/channel/album reading are browse context; ordering and paging are separate.
CATALOG_FILTER_KEYS = frozenset({
    'q', 'tags', 'tag_mode', 'sources', 'scope', 'media', 'type', 'attribute', 'site_domain', 'copy_status',
    'attribute_scope', 'country_mode', 'favorite', 'unviewed', 'archive',
    'duration_min', 'duration_max', 'added_from', 'added_to', 'target', 'folder', 'bookmark_group', 'presentation',
})
CATALOG_SORTS = (
    "newest", "daily", "recently_added", "relevance", "title", "random",
    "most_viewed", "recently_viewed", "favorites", "page_order", "series_order", "manual_order", "website_views", "personalized",
)

def _validate_filter_values(values):
    """Strict form validation; legacy saved queries retain tolerant loading."""
    if 'sources' in values and (not isinstance(values['sources'], list) or not values['sources']
        or set(values['sources']) - set(CATALOG_SOURCES)):
        raise ValueError('至少選擇一個有效來源。')
    for key, allowed in [('copy_status', set(COPY_STATUS_LABELS)), ('media', set(MEDIA_LABELS)), ('scope', {'', 'all', 'gallery', 'resources'}),
                 ('archive', {'', 'active', 'archived'}), ('attribute_scope', {'', 'effective', 'members'}),
                 ('country_mode', {'', 'any', 'all'}), ('presentation', {'', 'works'})]:
        if values.get(key) and values[key] not in allowed:
            raise ValueError('搜尋篩選包含不支援的選項。')
    for key in ('duration_min', 'duration_max'):
        if values.get(key) not in (None, ''):
            try:
                number = float(values[key])
            except (ValueError, TypeError):
                raise ValueError('時長請填大於或等於零的秒數。') from None
            if not math.isfinite(number) or number < 0:
                raise ValueError('時長請填大於或等於零的秒數。')
    for key in ('added_from', 'added_to'):
        if values.get(key):
            try:
                date.fromisoformat(values[key])
            except (ValueError, TypeError):
                raise ValueError('加入日期請使用年-月-日。') from None


def _json(value: Any, fallback: Any) -> Any:
    if value in (None, ""):
        return fallback
    if isinstance(value, (dict, list)):
        return value
    try:
        return json.loads(str(value))
    except (TypeError, ValueError, json.JSONDecodeError):
        return fallback


def _normalize_tag(value: str) -> str:
    return " ".join(str(value or "").strip().casefold().split())[:160]


@dataclass(frozen=True)
class CatalogQuery:
    q: str = ""
    channel: str = ""
    album_reading: bool = False
    presentation: str = ''
    mode: str = ""
    scope: str = "all"
    sources: tuple[str, ...] = CATALOG_SOURCES
    item_type: str = ""
    media: str = ""
    copy_status: str = ""
    site_domain: str = ""
    bookmark_group: str = ""
    folder: str = ""
    target: str = ""
    tags: tuple[str, ...] = ()
    attribute: tuple[str, ...] = ()
    attribute_scope: str = 'effective'
    country_mode: str = 'any'
    tag_mode: str = "any"
    favorite: bool = False
    unviewed: bool = False
    archive: str = "active"
    duration_min: float | None = None
    duration_max: float | None = None
    added_from: str = ""
    added_to: str = ""
    sort: str = "recently_added"
    reverse: bool = False
    seed: int = 0
    limit: int = 48
    cursor: str = ""

    @classmethod
    def create(cls, *, strict_filters: bool = False, **values: Any) -> "CatalogQuery":
        if strict_filters:
            _validate_filter_values(values)
        copy_status = str(values.get('copy_status') or '')
        mode = str(values.get('mode') or '')
        if mode:
            from .modes import normalize_mode
            mode = normalize_mode(mode)
        target = str(values.get("target") or "")
        if target:
            from .targets import BrowseTarget
            target = BrowseTarget.parse(target).key
        raw_sources = values.get("sources") or CATALOG_SOURCES
        if isinstance(raw_sources, str):
            raw_sources = raw_sources.split(",")
        sources = tuple(
            dict.fromkeys(
                value.strip().lower()
                for raw in raw_sources
                for value in str(raw).split(",")
                if value.strip().lower() in CATALOG_SOURCES
            )
        ) or CATALOG_SOURCES
        raw_tags = values.get("tags") or ()
        if isinstance(raw_tags, str):
            raw_tags = raw_tags.split(",")
        tags = tuple(
            dict.fromkeys(
                normalized
                for raw_tag in raw_tags
                for tag in str(raw_tag).split(",")
                if (normalized := _normalize_tag(tag))
            )
        )
        sort = str(values.get("sort") or ('relevance' if str(values.get('q') or '').strip() else 'recently_added')).strip().lower()
        if sort == 'newest' or (sort == 'relevance' and not str(values.get('q') or '').strip()):
            sort = 'recently_added'
        try:
            limit = max(1, min(int(values.get("limit") or 48), 100))
        except (TypeError, ValueError):
            limit = 48
        try:
            seed = max(0, int(values.get("seed") or 0))
        except (TypeError, ValueError):
            seed = 0

        if sort == 'daily' and not seed:
            from .daily import today
            seed = today()

        def number(name: str) -> float | None:
            try:
                raw = values.get(name)
                return float(raw) if raw not in (None, "") else None
            except (TypeError, ValueError):
                return None

        scope = str(values.get("scope") or "all").strip().lower()
        from .classification import parse_attributes, country_filter_mode
        attributes = parse_attributes(values.get('attribute'))
        channel = str(values.get("channel") or "").strip().lower()
        if channel and channel not in CHANNEL_LABELS:
            raise ValueError("不支援的瀏覽專區。")
        album_reading = values.get('album_reading') in (True, 1, '1', 'true', 'yes')
        if album_reading and (channel != 'album' or not target.startswith('eagle_folder:')):
            raise ValueError('圖集閱讀需要漫畫／圖集專區及明確的 Eagle 圖集。')
        media = str(values.get('media') or '').strip().lower()
        if channel in MEDIA_CHANNELS:
            media = '' if album_reading else channel
        fixed_mode = channel if channel in MODE_CHANNELS else ''
        query = cls(
            q=str(values.get("q") or "").strip()[:300],
            channel=channel,
            album_reading=album_reading,
            presentation='works' if values.get('presentation') == 'works' and not album_reading else '',
            mode=fixed_mode or mode,
            scope=scope if scope in {"all", "gallery", "resources"} else "all",
            sources=sources,
            item_type=str(values.get("item_type") or values.get("type") or "").strip().lower()[:40],
            media=media if media in MEDIA_LABELS else "",
            copy_status=copy_status if copy_status in COPY_STATUS_LABELS else '',
            site_domain=site_domain_filter(str(values.get('site_domain') or '')),
            bookmark_group=str(values.get("bookmark_group") or "").strip()[:500],
            folder=str(values.get("folder") or "").strip()[:500],
            target=target,
            tags=tags,
            attribute=attributes,
            attribute_scope='members' if values.get('attribute_scope') == 'members' else 'effective',
            country_mode=country_filter_mode(values.get('country_mode'), attributes),
            tag_mode="all" if str(values.get("tag_mode") or "any").lower() == "all" else "any",
            favorite=bool(values.get("favorite") in (True, 1, "1", "true", "yes")),
            unviewed=bool(values.get("unviewed") in (True, 1, "1", "true", "yes")),
            archive="archived" if values.get("archive") == "archived" else "active",
            duration_min=number("duration_min"),
            duration_max=number("duration_max"),
            added_from=str(values.get("added_from") or "")[:40],
            added_to=str(values.get("added_to") or "")[:40],
            sort=sort if sort in CATALOG_SORTS else "recently_added",
            reverse=values.get("reverse") in (True, 1, "1", "true", "yes"),
            seed=seed,
            limit=limit,
            cursor='' if fixed_mode and mode and fixed_mode != mode else str(values.get('cursor') or '')[:1000],
        )
        if strict_filters:
            if query.duration_min is not None and query.duration_max is not None and query.duration_min > query.duration_max:
                raise ValueError('最短秒數不能大於最長秒數。')
            if query.added_from and query.added_to and query.added_from > query.added_to:
                raise ValueError('開始日期不能晚於結束日期。')
        return query

    def has_filters(self) -> bool:
        """Whether membership has a real restriction, ignoring source order."""
        return bool(self.q or self.tags or self.bookmark_group or self.folder or self.target or self.media or self.item_type
                    or self.attribute or self.copy_status or self.site_domain or self.favorite or self.unviewed or self.archive == 'archived'
                    or self.duration_min is not None or self.duration_max is not None
                    or self.added_from or self.added_to or set(self.sources) != set(CATALOG_SOURCES)
                    or self.scope != 'all')

    def signature(self) -> str:
        payload = {**self.public_dict(), "cursor": None, "limit": None}
        return hashlib.sha256(json.dumps(signature_payload(payload), sort_keys=True).encode()).hexdigest()[:20]

    def filter_signature(self) -> str:
        """Return the cache key for metadata that is independent of paging.

        Exact totals depend on every filtering input, while the current
        availability facets intentionally remain catalog-wide.  Both are
        unchanged when a user advances a cursor or switches a
        presentation-only sort.  Keeping those dimensions out of the key lets
        successive Navigator pages reuse metadata safely without crossing
        filters.
        """
        payload = self.public_dict()
        for field in ("cursor", "limit", "sort", "reverse", "seed"):
            payload.pop(field, None)
        return hashlib.sha256(
            json.dumps(signature_payload(payload), sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()[:20]

    def filter_dict(self, *, exclude=()) -> dict[str, Any]:
        """Canonical membership rules without browse context, ordering or paging."""
        filters = {
            **({'presentation': self.presentation} if self.presentation else {}),
            "q": self.q,
            "scope": self.scope,
            "sources": list(self.sources),
            "type": self.item_type or None,
            **({"media": self.media} if self.media else {}),
            **({'copy_status': self.copy_status} if self.copy_status else {}),
            **({'site_domain': self.site_domain} if self.site_domain else {}),
            **({"bookmark_group": self.bookmark_group} if self.bookmark_group else {}),
            "folder": self.folder or None,
            **({"target": self.target} if self.target else {}),
            "tags": list(self.tags),
            **({'attribute': list(self.attribute), 'attribute_scope': self.attribute_scope}
               if self.attribute or self.attribute_scope != 'effective' else {}),
            **({'country_mode': self.country_mode}
               if self.country_mode != 'any' or any(v.startswith('country=') for v in self.attribute) else {}),
            "tag_mode": self.tag_mode,
            "favorite": self.favorite,
            "unviewed": self.unviewed,
            **({"archive": self.archive} if self.archive == "archived" else {}),
            "duration_min": self.duration_min,
            "duration_max": self.duration_max,
            "added_from": self.added_from or None,
            "added_to": self.added_to or None,
        }
        return {key: value for key, value in filters.items() if key not in exclude}

    def public_dict(self) -> dict[str, Any]:
        return {
            **self.filter_dict(),
            **({'channel': self.channel} if self.channel else {}),
            **({'album_reading': True} if self.album_reading else {}),
            **({'mode': self.mode} if self.mode else {}),
            "sort": self.sort,
            **({"reverse": True} if self.reverse else {}),
            "seed": self.seed or None,
            "limit": self.limit,
            "cursor": self.cursor or None,
        }

