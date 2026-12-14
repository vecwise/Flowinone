"""Read-only folder identities shared by the sidebar and Catalog predicates."""
import json
from pathlib import Path

from flask import g, has_request_context, url_for
from sqlalchemy import text

from src.flowinone import config
from src.file_handler.eagle_integration import get_eagle_catalog_folders

from .query import CatalogQuery, _json


def local_root(root):
    value = {'external': config.DB_route_external, 'internal': config.DB_route_internal}.get(root)
    return Path(value).expanduser().resolve() if value else None


def local_reference(reference):
    root, separator, path = reference.partition(':')
    if not separator or root not in {'external', 'internal'} or '\\' in path or path.startswith('/'):
        raise ValueError('本機資料夾入口格式不正確。')
    if any(part in {'.', '..'} for part in path.split('/') if part):
        raise ValueError('本機資料夾路徑不正確。')
    return root, path.rstrip('/')


def eagle_folders(database, *, allow_unindexed=False):
    from .targets import BrowseTargetService
    library = BrowseTargetService(database).eagle_library()
    cache = g.setdefault('workbench_eagle_folders', {}) if has_request_context() else {}
    unindexed = allow_unindexed and library == 'legacy'
    key = (str(database.path), library, unindexed)
    if key not in cache:
        try:
            observed, folders = get_eagle_catalog_folders(detailed=True)
            cache[key] = folders if observed == library or unindexed else {}
        except Exception:
            cache[key] = {}
    return library, cache[key]


def eagle_folder_paths(catalog, folder_ids, query):
    """Build one root-to-folder path per direct membership."""
    from .albums import album_source_key

    if not folder_ids or not catalog._eagle_allowed():
        return []
    library, folders = eagle_folders(catalog.database, allow_unindexed=True)
    with catalog.database.engine.connect() as conn:
        if not folders:
            raw = conn.execute(text(
                "SELECT metadata_json FROM runtime_state WHERE component='eagle_mode_folders'"
            )).scalar()
            snapshot = _json(raw, {})
            if snapshot.get('library') == library:
                folders = snapshot.get('folders', {})

        paths = []
        for leaf in dict.fromkeys(folder_ids):
            chain = {}
            folder_id = leaf
            while folder_id and folder_id not in chain:
                folder = folders.get(folder_id, {})
                chain[folder_id] = folder.get('name') or folder_id
                folder_id = folder.get('parent_id')
            paths.append(list(reversed(chain.items())))

        keys = {album_source_key(library, folder_id): folder_id for chain in paths for folder_id, _ in chain}
        albums = {}
        if 'eagle' in query.sources:
            albums = {keys[key]: item_id for key, item_id in conn.execute(text("""
                SELECT source_key, catalog_item_id FROM catalog_origins
                WHERE source_kind='eagle' AND stale=0
                  AND source_key IN (SELECT value FROM json_each(:keys))
            """), {'keys': json.dumps(list(keys))})}

    scope = CatalogQuery.create(channel='album', mode=query.mode, sources=query.sources, archive=query.archive)
    visible = catalog.matching_ids(scope, list(albums.values()))
    root = {'name': 'Eagle', 'url': url_for('eagle.list_all_eagle_folder', mode=query.mode)}
    result = []
    for chain in paths:
        crumbs = [root]
        for folder_id, name in chain:
            album_id = albums.get(folder_id)
            if album_id in visible:
                url = url_for('catalog.album_page', item_id=album_id, mode=query.mode, source=query.sources,
                              archive=query.archive if query.archive != 'active' else None)
            else:
                url = url_for('eagle.view_eagle_folder', eagle_folder_id=folder_id, mode=query.mode)
            crumbs.append({'name': name, 'url': url})
        result.append(crumbs)
    return result


def descendants(folders, folder_id):
    found = {folder_id}
    children = {}
    for key, folder in folders.items():
        children.setdefault(folder.get('parent_id'), []).append(key)
    pending = [folder_id]
    while pending:
        for child in children.get(pending.pop(), []):
            if child not in found:
                found.add(child)
                pending.append(child)
    return sorted(found)
