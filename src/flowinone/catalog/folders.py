"""Read-only folder identities shared by the sidebar and Catalog predicates."""
from pathlib import Path

from flask import g, has_request_context, url_for
from sqlalchemy import text

from src.flowinone import config
from src.file_handler.eagle_integration import get_eagle_catalog_folders

from .query import _json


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


def eagle_folder_paths(catalog, folder_ids, *, album_return=None):
    """Build one root-to-folder path per direct membership."""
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

    albums = {}
    if album_return:
        from .albums import folder_album_targets

        albums = folder_album_targets(catalog.database, folder_ids)
    root = {'name': 'Eagle', 'url': url_for('eagle.list_all_eagle_folder')}
    result = []
    for leaf in dict.fromkeys(folder_ids):
        chain = {}
        folder_id = leaf
        while folder_id and folder_id not in chain:
            folder = folders.get(folder_id, {})
            chain[folder_id] = {
                'name': folder.get('name') or folder_id,
                'url': url_for('eagle.view_eagle_folder', eagle_folder_id=folder_id),
            }
            folder_id = folder.get('parent_id')
        if leaf in albums:
            album_id, mode = albums[leaf]
            chain[leaf]['album_url'] = url_for('catalog.album_page', item_id=album_id, mode=mode,
                                                source='eagle', return_to=album_return)
        result.append([root, *reversed(chain.values())])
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
