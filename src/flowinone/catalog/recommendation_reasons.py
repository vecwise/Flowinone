"""Human-readable reasons shared by every Catalog recommendation surface."""

from __future__ import annotations


def recommendation_reason(reason: dict) -> str:
    shared = reason.get("shared") or []
    tags = reason.get("shared_tags") or [value[4:] for value in shared if value.startswith("tag:")]
    if tags:
        return f"共同標籤：{'、'.join(list(dict.fromkeys(tags))[:2])[:160]}"
    words = [value[5:] for value in shared if value.startswith("word:")]
    if words:
        return f"標題線索：{'、'.join(list(dict.fromkeys(words))[:2])[:160]}"
    if reason.get("same_source"):
        return "相同來源"
    return "相關內容"
