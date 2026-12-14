"""Explicit series ownership, confirmation, and Collection membership."""

import json
from urllib.parse import urlencode

from flask import url_for
from sqlalchemy import text

from src.flowinone.resource_library.models import new_id, utc_now_text

from .collections import Collection
from .query import CatalogQuery
from .query_params import query_pairs
from .series_preview import Installment, preview_series
from .user_state import user_state_transaction


SERIES_PREFIX = 'series-'


class SeriesChanged(ValueError):
    """The candidate or its confirmed membership changed since review."""


def series_query(collection_key, media, query):
    """Use the current mode and sources and open the confirmed episode order."""
    return CatalogQuery.create(
        target=f'collection:{collection_key}', media=media, channel='video' if media == 'video' else '',
        mode=query.mode, sources=query.sources, archive=query.archive, sort='series_order',
    )


class SeriesService:
    def __init__(self, database):
        self.database = database

    def get_collection(self, key):
        with self.database.engine.connect() as conn:
            row = conn.execute(text("SELECT label,media FROM catalog_series WHERE id=:id"),
                               {'id': key}).mappings().first()
        if row is None:
            raise LookupError(key)
        return Collection(key, row['label'], '', '手動確認的系列作品，依集數排列。', (), row['media'])

    def review(self):
        with self.database.engine.connect() as conn:
            groups = preview_series(self.database, connection=conn)
            assigned = dict(conn.execute(text(
                "SELECT catalog_item_id,series_id FROM catalog_series_members"
            )).tuples().all())
            saved = {row['id']: dict(row) for row in conn.execute(text("""
                SELECT s.id,s.label,s.numbering,count(m.catalog_item_id) AS total
                FROM catalog_series s LEFT JOIN catalog_series_members m ON m.series_id=s.id
                GROUP BY s.id ORDER BY flowinone_natural_key(s.label),s.id
            """)).mappings()}
        for group in groups:
            owners = set()
            for entry in group['entries']:
                entry['confirmed'] = saved.get(assigned.get(entry['id']))
                if entry['confirmed']:
                    owners.add(entry['confirmed']['id'])
            group['conflict'] = len(owners) > 1
            group['confirmed'] = saved[next(iter(owners))] if len(owners) == 1 else None
            if group['confirmed'] and group['confirmed']['numbering'] != group['entries'][0]['installment'].kind:
                group['conflict'] = True
        return [group for group in groups if any(not entry['confirmed'] for entry in group['entries'])], list(saved.values())

    def confirm(self, candidate_key, item_ids, expected_series):
        if not item_ids or len(set(item_ids)) != len(item_ids):
            raise ValueError('請勾選要納入系列的收藏，每筆只能選一次。')
        with user_state_transaction(self.database) as conn:
            # The Worker and Web can both write. Hold a snapshot through validation and insert.
            conn.exec_driver_sql('BEGIN IMMEDIATE')
            group = next((group for group in preview_series(self.database, connection=conn)
                          if group['key'] == candidate_key), None)
            if group is None:
                raise SeriesChanged('候選資料已變更，請重新核對作品與集數。')
            entries = {entry['id']: entry['installment'] for entry in group['entries']}
            if not entries.keys() >= set(item_ids):
                raise ValueError('只能確認這個候選清單內的作品。')
            assignments = dict(conn.execute(text("""
                SELECT catalog_item_id,series_id FROM catalog_series_members
                WHERE catalog_item_id IN (SELECT value FROM json_each(:ids))
            """), {'ids': json.dumps(list(entries))}).tuples().all())
            owners = set(assignments.values())
            if len(owners) > 1:
                raise SeriesChanged('這個候選包含不同已確認系列的作品，請重新核對歸屬。')

            current_series = next(iter(owners), '')
            new_members = [item_id for item_id in item_ids if item_id not in assignments]
            if current_series != expected_series:
                if not expected_series and current_series and not new_members:
                    return current_series
                raise SeriesChanged('系列歸屬已變更，請重新核對要確認的收藏。')

            numbering = next(iter(entries.values())).kind
            if current_series:
                saved = conn.execute(text("SELECT numbering,media FROM catalog_series WHERE id=:id"),
                                     {'id': current_series}).one()
                if (saved.numbering, saved.media) != (numbering, group['media']):
                    raise SeriesChanged('這次辨識的媒體或集數格式與已確認系列不同。')
            else:
                if len({entries[item_id] for item_id in item_ids}) < 2:
                    raise ValueError('建立系列需要勾選至少兩個不同集數。')
                current_series = SERIES_PREFIX + new_id()
                conn.execute(text("""INSERT INTO catalog_series(id,label,media,numbering,created_at)
                    VALUES(:id,:label,:media,:numbering,:now)"""),
                    dict(id=current_series, label=group['name'], media=group['media'], numbering=numbering, now=utc_now_text()))
            if new_members:
                conn.execute(text("""INSERT INTO catalog_series_members(catalog_item_id,series_id,season,episode)
                    VALUES(:item,:series,:season,:episode)"""), [
                    dict(item=item_id, series=current_series, season=entries[item_id].season, episode=entries[item_id].number)
                    for item_id in new_members
                ])
        return current_series


def series_navigation(catalog, item_id, query):
    """Detail links use confirmed order in the same browse visibility scope."""
    with catalog.database.engine.connect() as conn:
        rows = list(conn.execute(text("""
            SELECT s.id AS series_id,s.label,s.media,s.numbering,m.catalog_item_id AS id,m.season,m.episode,i.title
            FROM catalog_series_members own
            JOIN catalog_series s ON s.id=own.series_id
            JOIN catalog_series_members m ON m.series_id=s.id
            JOIN catalog_items i ON i.id=m.catalog_item_id
            WHERE own.catalog_item_id=:id
            ORDER BY m.season,m.episode,m.catalog_item_id
        """), {'id': item_id}).mappings())
    if not rows:
        return None
    series = rows[0]
    scope = series_query(series['series_id'], series['media'], query)
    visible = catalog.matching_ids(scope, [row['id'] for row in rows])
    if item_id not in visible:
        return None
    collection_url = url_for('catalog.navigator_page') + '?' + urlencode(query_pairs(scope))
    endpoint = 'catalog.video_watch' if series['media'] == 'video' else 'catalog.album_page'
    entries = [
        {'id': row['id'], 'title': row['title'], 'order': (row['season'], row['episode']),
         'episode': Installment(series['numbering'], row['season'], row['episode']).label,
         'url': url_for(endpoint, item_id=row['id'], mode=scope.mode, source=scope.sources,
                        archive=scope.archive if scope.archive != 'active' else None, return_to=collection_url)}
        for row in rows if row['id'] in visible
    ]
    current = next(entry for entry in entries if entry['id'] == item_id)
    previous = next((entry for entry in reversed(entries) if entry['order'] < current['order']), None)
    following = next((entry for entry in entries if entry['order'] > current['order']), None)
    return {'label': series['label'], 'collection_url': collection_url, 'entries': entries,
            'current': item_id, 'previous': previous, 'next': following}
