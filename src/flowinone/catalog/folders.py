"""Read-only folder identities shared by the sidebar and Catalog predicates."""
from pathlib import Path

from flask import g, has_request_context

from src.flowinone import config
from src.file_handler.eagle_integration import get_eagle_catalog_folders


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


def eagle_folders(database):
    from .targets import BrowseTargetService
    library = BrowseTargetService(database).eagle_library()
    cache = g.setdefault('workbench_eagle_folders', {}) if has_request_context() else {}
    key = (str(database.path), library)
    if key not in cache:
        try:
            observed, folders = get_eagle_catalog_folders(detailed=True)
            cache[key] = folders if observed == library else {}
        except Exception:
            cache[key] = {}
    return library, cache[key]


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
