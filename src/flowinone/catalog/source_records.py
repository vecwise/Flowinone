"""Apply Catalog membership to live source batches without changing their order."""
import json
from urllib.parse import parse_qs, unquote, urlsplit

from sqlalchemy import text

from src.flowinone.resource_library.canonical import normalize_resource_url
from .query import CatalogQuery


def _record_keys(record, source):
    keys = {str(record.get(key) or '') for key in ('id', 'source_key', 'relative_path', 'source_path')}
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
    mode = normalize_mode(mode)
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
        rows = conn.execute(text(f'''SELECT o.catalog_item_id,o.source_key,o.source_path,o.original_url,o.detail_uri,
            CASE WHEN json_valid(o.metadata_json) THEN json_extract(o.metadata_json,'$.folder_id') END folder_id
            FROM catalog_origins o WHERE o.source_kind=:source {'AND o.stale=0' if mode_only else ''} AND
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
    candidates = list({row['catalog_item_id'] for row in rows})
    modes = ModeService(database)
    navigation = {'folder', 'tag'}
    mode_allowed = modes.matching_ids(candidates, mode) if mode_only or any(
        (record.get('media_type') or record.get('item_type')) in navigation for record in records
    ) else set()
    allowed = mode_allowed if mode_only else CatalogService(database).matching_ids(
        CatalogQuery.create(sources=[source], mode=mode), candidates,
    )
    filtered = []
    for record, (identifiers, root) in zip(records, references):
        indexed = {item_id for key in identifiers for item_id, indexed_root in by_key.get(key, ())
                   if root is None or root == indexed_root}
        is_navigation = (record.get('media_type') or record.get('item_type')) in navigation
        visible = mode_allowed if is_navigation else allowed
        if (indexed and indexed.intersection(visible)) or (not indexed and modes.record_mode(record, source) == mode):
            if is_navigation:
                record = {**record, 'thumbnail_route': '/static/collection_' + ('non_h' if mode == 'non-h' else mode) + '.svg'}
            filtered.append(record)
    return filtered
