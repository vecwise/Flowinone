"""Validated Catalog filter values and their stable query signatures."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import Any

from .media import MEDIA_LABELS
from .channels import CHANNEL_LABELS

CATALOG_SOURCES = ("local", "eagle", "bookmarks", "resources")
CATALOG_SORTS = (
    "newest", "recently_added", "relevance", "title", "random",
    "most_viewed", "recently_viewed", "favorites", "page_order", "website_views", "personalized",
)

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


def _search_terms(query: str) -> list[str]:
    """Ignore standalone separators which unicode61 does not index as words."""
    return [
        token for token in re.findall(r"[\w\u3400-\u9fff-]+", query, flags=re.UNICODE)
        if any(character.isalnum() for character in token)
    ][:24]


def _fts_query(query: str) -> str:
    return " AND ".join(f'"{token.replace(chr(34), chr(34) * 2)}"*' for token in _search_terms(query))


@dataclass(frozen=True)
class CatalogQuery:
    q: str = ""
    channel: str = ""
    album_reading: bool = False
    mode: str = ""
    scope: str = "all"
    sources: tuple[str, ...] = CATALOG_SOURCES
    item_type: str = ""
    media: str = ""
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
    def create(cls, **values: Any) -> "CatalogQuery":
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
        media = '' if album_reading else channel or str(values.get("media") or "").strip().lower()
        return cls(
            q=str(values.get("q") or "").strip()[:300],
            channel=channel,
            album_reading=album_reading,
            mode=mode,
            scope=scope if scope in {"all", "gallery", "resources"} else "all",
            sources=sources,
            item_type=str(values.get("item_type") or values.get("type") or "").strip().lower()[:40],
            media=media if media in MEDIA_LABELS else "",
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
            cursor=str(values.get("cursor") or "")[:1000],
        )

    def signature(self) -> str:
        payload = {**self.public_dict(), "cursor": None, "limit": None}
        return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()[:20]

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
            json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()[:20]

    def public_dict(self) -> dict[str, Any]:
        return {
            "q": self.q,
            **({"channel": self.channel} if self.channel else {}),
            **({'album_reading': True} if self.album_reading else {}),
            **({'mode': self.mode} if self.mode else {}),
            "scope": self.scope,
            "sources": list(self.sources),
            "type": self.item_type or None,
            **({"media": self.media} if self.media else {}),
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
            "sort": self.sort,
            **({"reverse": True} if self.reverse else {}),
            "seed": self.seed or None,
            "limit": self.limit,
            "cursor": self.cursor or None,
        }

