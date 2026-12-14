"""Video detail metadata and links into a fresh video search."""

from dataclasses import replace
from urllib.parse import urlencode

from flask import url_for
from sqlalchemy import text

from .classification import EAGLE_REFRESH_NOTE_PREFIX
from .query import CatalogQuery
from .query_params import query_pairs


def video_metadata_context(catalog, item, query, targets):
    scope = CatalogQuery.create(channel='video', mode=query.mode, sources=query.sources, archive=query.archive)
    item_id = item['id']

    def search_url(target):
        return url_for('catalog.navigator_page') + '?' + urlencode(query_pairs(target))

    groups = {}
    for entry in targets:
        groups.setdefault(entry['kind'], {})[entry['label']] = search_url(replace(scope, target=entry['target']))
    facts = []
    for key, field in item['classification']['fields'].items():
        if key == 'browse_mode' or not field['values']:
            continue
        if key not in {'people', 'topics'}:
            facts.append(field)
            continue
        if not field['conflict']:
            entries = groups.setdefault('person' if key == 'people' else 'topic', {})
            for value in field['values']:
                if value and len(value) <= 300 and not any(char in value for char in '\n\r'):
                    entries[value] = search_url(replace(scope, attribute=(f'{key}={value}',)))

    has_note = False
    if 'eagle' in scope.sources and catalog._eagle_allowed():
        with catalog.database.engine.connect() as conn:
            has_note = bool(conn.execute(text("""
                SELECT 1 FROM catalog_origins o
                JOIN catalog_metadata_inputs m ON m.catalog_item_id=o.catalog_item_id
                    AND m.source=:prefix||o.source_key
                WHERE o.catalog_item_id=:id AND o.source_kind='eagle' AND o.stale=0
                LIMIT 1
            """), {'id': item_id, 'prefix': EAGLE_REFRESH_NOTE_PREFIX}).scalar())
    return {
        'groups': [
            {'kind': kind, 'label': label, 'entries': groups[kind].items()}
            for kind, label in (('person', '人物'), ('topic', '題材'), ('tag', '標籤'), ('eagle_folder', '資料夾'))
            if groups.get(kind)
        ],
        'facts': facts,
        'note_url': url_for('local.inventory_detail', item_id=item_id) + '#eagle-refresh-notes' if has_note else None,
    }
