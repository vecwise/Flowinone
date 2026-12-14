"""Choose representative thumbnails for Eagle's source folders in the current mode."""

from collections import defaultdict
import json
import os
from pathlib import Path
from urllib.parse import unquote, urlsplit

from sqlalchemy import text

from src.file_handler import eagle_integration
from src.file_handler.models import ExternalServiceError
from src.file_handler.paths import IMAGE_EXTENSIONS, VIDEO_EXTENSIONS, _media_thumbnail_candidates
from src.flowinone.ordering import natural_sort_key

from .browse import CatalogService
from .folders import eagle_folders
from .presentation import _card_thumbnail
from .query import CatalogQuery, _json
from .source_records import filter_source_records


def _usable_cover(reference, root):
    if not reference or not reference.startswith('/serve_thumbnail/'):
        return False
    path = unquote(urlsplit(reference).path.removeprefix('/serve_thumbnail/'))
    source = Path(path if os.name == 'nt' else '/' + path.lstrip('/')).resolve()
    if not source.is_relative_to(root) or not source.is_file():
        return False
    ext = source.suffix.lower().lstrip('.')
    return ext in IMAGE_EXTENSIONS or (ext in VIDEO_EXTENSIONS and any(
        Path(poster).is_file() for poster in _media_thumbnail_candidates(source)
    ))


def eagle_folder_covers(database, folder_ids, mode):
    """Prefer an explicit visible cover, then a nearby browsable image or video."""
    if not folder_ids:
        return {}
    catalog = CatalogService(database)
    if not catalog._eagle_allowed():
        return {}
    _, folders = eagle_folders(database, allow_unindexed=True)
    # Precompute visible ancestors so parents can get a cover from a child.
    ancestors = {}
    explicit = defaultdict(list)
    for folder_id in folder_ids:
        if cover_id := folders.get(folder_id, {}).get('cover_id'):
            explicit[cover_id].append(folder_id)
        ancestors[folder_id] = {folder_id: 0}
    for folder_id in folders:
        chain = {}
        current = folder_id
        while current and current not in chain:
            chain[current] = len(chain)
            current = folders.get(current, {}).get('parent_id')
        ancestors[folder_id] = {key: depth for key, depth in chain.items() if key in folder_ids}

    wanted = [folder_id for folder_id, targets in ancestors.items() if targets]
    scope = CatalogQuery.create(mode=mode, sources=('eagle',))
    selected, params = catalog.membership_query(scope)
    try:
        root = Path(eagle_integration._get_eagle_library_path()).resolve()
    except ExternalServiceError:
        return {}

    candidates = defaultdict(list)
    with database.engine.connect() as conn:
        rows = conn.execute(text(f"""
            SELECT i.id,i.title,i.item_type,i.thumbnail_ref,o.source_key,o.metadata_json
            FROM ({selected}) visible JOIN catalog_items i ON i.id=visible.id
            JOIN catalog_origins o ON o.catalog_item_id=i.id AND o.source_kind='eagle' AND o.stale=0
            WHERE i.item_type IN ('image','video')
              AND (o.source_key IN (SELECT value FROM json_each(:cover_ids)) OR EXISTS (
                  SELECT 1 FROM json_each(CASE WHEN json_valid(o.metadata_json) THEN o.metadata_json ELSE '{{}}' END,
                                         '$.folders') folder
                  WHERE CASE folder.type WHEN 'text' THEN folder.value WHEN 'object' THEN
                    COALESCE(json_extract(folder.value,'$.id'),json_extract(folder.value,'$.folderId'),
                             json_extract(folder.value,'$.folder_id')) END IN (SELECT value FROM json_each(:folder_ids))
              ))
        """), {**params, 'cover_ids': json.dumps(list(explicit)), 'folder_ids': json.dumps(wanted)}).mappings()
        for row in rows:
            metadata = _json(row['metadata_json'], {})
            reference = _card_thumbnail(row, {'source_kind': 'eagle'}, metadata, album_reading=True)
            if not reference or not reference.startswith('/serve_thumbnail/'):
                continue
            rank = (row['item_type'] != 'image', natural_sort_key(row['title']), row['source_key'])
            for folder_id in explicit.get(row['source_key'], ()):
                candidates[folder_id].append(((0, 0, *rank), reference))
            for member in eagle_integration._extract_folder_ids(metadata.get('folders')):
                for folder_id, depth in ancestors.get(member, {}).items():
                    candidates[folder_id].append(((1, depth, *rank), reference))

    covers = {}
    for folder_id, ranked in candidates.items():
        for _, reference in sorted(ranked):
            if _usable_cover(reference, root):
                covers[folder_id] = reference
                break
    return covers


def eagle_smart_folder_covers(database, records, mode):
    """Use Eagle's ranked smart-folder results after applying source visibility."""
    candidates = [item for record in records for item in record.get('cover_candidates', [])]
    if not candidates:
        return {}
    try:
        root = Path(eagle_integration._get_eagle_library_path()).resolve()
    except ExternalServiceError:
        return {}
    visible = {item['id'] for item in filter_source_records(database, candidates, 'eagle', mode)}
    covers = {}
    for record in records:
        for item in record.get('cover_candidates', []):
            if item['id'] not in visible:
                continue
            card = {'item_type': item['media_type'], 'thumbnail_ref': item['thumbnail_route']}
            reference = _card_thumbnail(card, {'source_kind': 'eagle'}, {}, album_reading=True)
            if _usable_cover(reference, root):
                covers[record['id']] = reference
                break
    return covers
