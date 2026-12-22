"""Video Collection navigation and membership links."""

from dataclasses import replace
import json
from urllib.parse import urlencode, urlsplit

from flask import url_for
from sqlalchemy import text

from .collections import get_collection
from .query_params import query_pairs
from .presentation import visible_items
from .series import series_query
from .smart_collections import SmartCollectionService
from .video_playback import video_watch_url
from .video_durations import video_duration_label


PLAYLIST_WINDOW = 6


def _playlist_cards(catalog, ids, query, return_to):
    with catalog.database.engine.connect() as conn:
        rows = conn.execute(text('''
            SELECT i.id,i.title,i.item_type,i.thumbnail_ref,i.duration_seconds
            FROM json_each(:ids) wanted JOIN catalog_items i ON i.id=wanted.value
            ORDER BY wanted.key
        '''), {'ids': json.dumps(ids)}).mappings()
        items = [dict(row) for row in rows]
    cards = visible_items(catalog, {'items': items}, query)
    for card in cards:
        card['reader_uri'] = card['watch_uri'] = video_watch_url(card['id'], query.mode, return_to)
        card['duration_label'] = video_duration_label(card['duration_seconds'])
    return cards


def playlist_navigation(catalog, item_id, query, return_to, offset=0):
    """Keep stepping in the ordered Navigator results that opened this video."""
    if (not return_to or urlsplit(return_to).path.rstrip('/') != '/navigator'
            or (query.sort == 'random' and not query.seed)):
        return None
    label = '目前影片列表'
    if query.target.startswith('collection:'):
        try:
            collection = get_collection(query.target.partition(':')[2], catalog.database)
        except LookupError:
            return None
        if collection.mode and collection.mode != query.mode:
            return None
        label = collection.label
    position = catalog.ordered_neighbors(query, item_id, PLAYLIST_WINDOW, offset)
    if not position:
        return None
    return {
        'next_offset': offset + PLAYLIST_WINDOW if position['first'] + PLAYLIST_WINDOW <= position['total'] else None,
        'label': label, 'position': position['position'], 'total': position['total'],
        'previous': video_watch_url(position['previous'], query.mode, return_to) if position['previous'] else None,
        'next': video_watch_url(position['next'], query.mode, return_to) if position['next'] else None,
        'cards': _playlist_cards(catalog, position['entries'], query, return_to),
        'url': return_to,
    }


def series_playlist_navigation(catalog, item_id, scope, series, offset=0):
    entries = series['entries']
    index = next(i for i, entry in enumerate(entries) if entry['id'] == item_id)
    start = (max(0, index - 1) if len(entries) > PLAYLIST_WINDOW else 0) + offset
    ids = [entry['id'] for entry in entries[start:start + PLAYLIST_WINDOW]]
    return {
        'next_offset': offset + PLAYLIST_WINDOW if start + PLAYLIST_WINDOW < len(entries) else None,
        'label': series['label'], 'position': index + 1, 'total': len(entries),
        'previous': series['previous']['url'] if series['previous'] else None,
        'next': series['next']['url'] if series['next'] else None,
        'cards': _playlist_cards(catalog, ids, scope, series['collection_url']),
        'url': series['collection_url'],
    }


def containing_playlists(catalog, item_id, scope):
    """Link to saved video playlists that contain the current video in this scope."""
    candidates = {}
    with catalog.database.engine.connect() as conn:
        for row in conn.execute(text("""
            SELECT s.id, s.label, m.catalog_item_id
            FROM catalog_series_members anchor
            JOIN catalog_series s ON s.id = anchor.series_id
            JOIN catalog_series_members m ON m.series_id = s.id
            WHERE anchor.catalog_item_id = :item_id AND s.media = 'video'
            ORDER BY s.label, s.id
        """), {'item_id': item_id}):
            if row.id not in candidates:
                candidates[row.id] = row.label, series_query(row.id, 'video', scope), set()
            candidates[row.id][2].add(row.catalog_item_id)

    smart = SmartCollectionService(catalog.database)
    eagle_allowed = catalog._eagle_allowed()
    for collection in smart.list():
        if collection.mode != scope.mode:
            continue
        members = smart.member_ids(collection, sources=scope.sources, eagle_allowed=eagle_allowed,
                                   archive=scope.archive)
        if item_id in members:
            query = replace(scope, target=f'collection:{collection.key}')
            candidates[collection.key] = collection.label, query, members
    if not candidates:
        return []

    candidate_ids = set().union(*(members for _, _, members in candidates.values()))
    sql, params = catalog.membership_query(scope, candidate_ids=candidate_ids)
    with catalog.database.engine.connect() as conn:
        visible = frozenset(conn.execute(text(sql), params).scalars())
    if item_id not in visible:
        return []
    return [
        {
            'id': key,
            'label': label,
            'url': url_for('catalog.navigator_page') + '?' + urlencode(query_pairs(query)),
            'count': len(visible.intersection(members)),
        }
        for key, (label, query, members) in candidates.items()
    ]
