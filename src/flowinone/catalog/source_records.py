"""Apply Catalog membership to live source batches without changing their order."""
import json
from urllib.parse import parse_qs, unquote, urlsplit

from sqlalchemy import text

from src.flowinone.resource_library.canonical import normalize_resource_url
from .query import CatalogQuery


def _record_keys(record, source):
    keys = {str(record.get(key) or '') for key in ('id', 'source_key', 'relative_path', 'source_path')}
    # Several Eagle assets can share a page URL but have distinct mode and hide decisions.
    if source == 'eagle' and record.get('id'):
        return keys - {''}, None
    value = record.get('original_url') or record.get('url') or ''
    root = None
    if str(value).startswith(('http://', 'https://')):
        keys.add(value)
        try:
            keys.add(normalize_resource_url(value))
        except ValueError:
            pass
    elif source == 'local':
        target = urlsplit(value)
        if target.path.startswith(('/image/', '/video/')):
            keys.add(unquote(target.path.split('/', 2)[2]).rstrip('/'))
            root = parse_qs(target.query).get('src', ['external'])[0]
    return keys - {''}, root


def filter_source_records(database, records, source, mode, *, mode_only=False):
    """Keep live navigation/new items; filter indexed content through Catalog.

    Source loaders still own focus rules, hierarchy, batch order and paging.
    Known stale/hidden/archived items cannot reappear as unindexed fallbacks.
    Detail mode guards may request the original mode-only policy explicitly.
    """
    from .browse import CatalogService
    from .modes import ModeService, normalize_mode

    if not records:
        return []
    # Only Eagle management lists span modes. Individual viewers still require a mode.
    management = source == 'eagle' and mode is None and not mode_only
    mode = '' if management else normalize_mode(mode)
    if mode == 'music' and source != 'bookmarks':
        return []
    references = [_record_keys(record, source) for record in records]
    if source == 'local':
        from .folders import local_root
        external = local_root('external')
        same_root = external is not None and external == local_root('internal')
        if same_root:
            references = [(keys, 'external' if root == 'internal' else root) for keys, root in references]
    else:
        same_root = False
    keys = sorted(set().union(*(reference[0] for reference in references)))
    with database.engine.connect() as conn:
        rows = conn.execute(text(f'''SELECT i.browse_mode,o.catalog_item_id,o.source_key,o.source_path,o.original_url,o.detail_uri,
            CASE WHEN json_valid(o.metadata_json) THEN json_extract(o.metadata_json,'$.folder_id') END folder_id
            FROM catalog_origins o JOIN catalog_items i ON i.id=o.catalog_item_id WHERE o.source_kind=:source {'AND o.stale=0' if mode_only else ''} AND
            (o.catalog_item_id IN (SELECT value FROM json_each(:keys))
             OR o.source_key IN (SELECT value FROM json_each(:keys))
             OR o.source_path IN (SELECT value FROM json_each(:keys))
             OR o.original_url IN (SELECT value FROM json_each(:keys))
             OR (json_valid(o.metadata_json) AND json_extract(o.metadata_json,'$.folder_id') IN (SELECT value FROM json_each(:keys))))'''),
            {'source': source, 'keys': json.dumps(keys)}).mappings().all()
    by_key = {}
    for row in rows:
        root = parse_qs(urlsplit(row['detail_uri'] or '').query).get('src', ['external'])[0] if source == 'local' else None
        if same_root:
            root = 'external'
        for key in ('catalog_item_id', 'source_key', 'source_path', 'original_url', 'folder_id'):
            if row[key]:
                by_key.setdefault(str(row[key]), set()).add((row['catalog_item_id'], root))
    item_modes = {row['catalog_item_id']: row['browse_mode'] for row in rows}
    candidates = list(item_modes)
    modes = ModeService(database)
    navigation = {'folder', 'tag'}
    mode_allowed = {key for key, value in item_modes.items() if management or value == mode}
    if mode == 'music':
        mode_allowed = modes.matching_ids(candidates, mode)
    allowed = mode_allowed if mode_only else CatalogService(database).matching_ids(
        CatalogQuery.create(sources=[source], mode=mode), candidates,
    )
    filtered = []
    for record, (identifiers, root) in zip(records, references):
        indexed = {item_id for key in identifiers for item_id, indexed_root in by_key.get(key, ())
                   if root is None or root == indexed_root}
        is_navigation = (record.get('media_type') or record.get('item_type')) in navigation
        visible = mode_allowed if is_navigation else allowed
        if indexed:
            match = next(iter(indexed & visible), None)
            if match is None:
                continue
            item_mode = item_modes[match]
        else:
            item_mode = modes.record_mode(record, source)
            if mode == 'music' and item_mode == 'non-h' and modes.in_folder(record, 'music'):
                item_mode = 'music'
            if not management and item_mode != mode:
                continue
        if is_navigation:
            cover = 'non_h' if mode in ('', 'non-h') else mode
            record = {**record, 'thumbnail_route': f'/static/collection_{cover}.svg'}
        elif management:
            record = {**record, 'browse_mode': item_mode}
        filtered.append(record)
    return filtered
