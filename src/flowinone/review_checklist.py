"""Shared local checklist validation and deterministic confirmation references."""
from __future__ import annotations

from urllib.parse import urlsplit


def prepare_items(items: list[dict]) -> list[dict]:
    if not isinstance(items, list):
        raise ValueError('Review input must be a JSON array')
    unique = {}
    for item in items:
        if not isinstance(item, dict):
            raise ValueError('Each review item must be a JSON object')
        for key in ('id', 'title', 'original_url', 'reason'):
            if not isinstance(item.get(key), str) or not item[key].strip():
                raise ValueError(f'Each review item needs a non-empty string: {key}')
        item = {key: item[key] for key in ('id', 'title', 'original_url', 'reason')}
        previous = unique.get(item['id'])
        if previous and previous != item:
            raise ValueError('A Catalog ID has conflicting review entries')
        unique[item['id']] = item
    def order(item):
        try:
            host = urlsplit(item['original_url']).hostname or ''
        except ValueError:
            host = ''
        return host, item['title'].casefold(), item['id']
    return [dict(item, review_id=f'R{number:03d}')
            for number, item in enumerate(sorted(unique.values(), key=order), 1)]
