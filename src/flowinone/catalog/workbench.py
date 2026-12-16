"""Source-owned folder shortcuts, with exact descendant counts in one query."""
from sqlalchemy import text

from . import home_cache
from .bookmark_archive import origin_archive_sql
from .browse import CatalogService
from .channels import CHANNEL_LABELS, MEDIA_CHANNELS


def local_load_url(query, root, path):
    from flask import url_for
    from urllib.parse import urlencode
    from .blueprint import _navigator_query_pairs
    return url_for('catalog.workbench_local_children') + '?' + urlencode(
        [*_navigator_query_pairs(query), ('root',root), ('path',path)])


def _mode_sql(database, mode, media='', bookmark_group=''):
    clause, params = '1=1', {}
    if mode:
        from .modes import ModeService
        clause, params = ModeService(database).predicate(mode)
    if media:
        from .media import media_category_sql
        clause += f' AND ({media_category_sql(reviewed=True)})=:browse_media'
        params = {**params, 'browse_media': media}
    if bookmark_group:
        from .modes import folder_pattern
        clause += " AND o.source_kind='bookmarks' AND json_extract(o.metadata_json,'$.folder_path') REGEXP :sidebar_group"
        params['sidebar_group'] = folder_pattern(bookmark_group)
    return clause, params


def library_counts(database, sources, *, eagle_allowed=True, mode='', media='', cached_only=False, bookmark_group=''):
    selected = [source for source in sources if (source != 'eagle' or eagle_allowed)
                and (mode != 'music' or source == 'bookmarks')]
    if not selected:
        return dict(all=0, favorites=0, unviewed=0, archived=0)
    cache_key = (CatalogService(database)._browse_revision(), selected, mode, media)
    if bookmark_group:
        cache_key += (bookmark_group,)
    cached = home_cache.load(database, 'navigator:sidebar_counts', cache_key)
    if cached is not None or cached_only:
        return cached or {}
    params = {f'source_{index}': source for index, source in enumerate(selected)}
    source_marks = ','.join(':'+key for key in params)
    mode_clause, mode_params = _mode_sql(database, mode, media, bookmark_group)
    params.update(mode_params)
    active = origin_archive_sql('o')
    with database.engine.connect() as conn:
        row = conn.execute(text(f"""
            SELECT COUNT(DISTINCT CASE WHEN {active} THEN i.id END) AS total,
                COUNT(DISTINCT CASE WHEN {active} AND us.favorite=1 THEN i.id END) AS favorites,
                COUNT(DISTINCT CASE WHEN {active} AND COALESCE(us.open_count,0)=0 THEN i.id END) AS unviewed,
                COUNT(DISTINCT CASE WHEN {origin_archive_sql('o','archived')} THEN i.id END) AS archived
            FROM catalog_items i JOIN catalog_origins o ON o.catalog_item_id=i.id
            LEFT JOIN item_user_state us ON us.catalog_item_id=i.id
            WHERE i.is_deleted=0 AND o.stale=0 AND COALESCE(us.hidden,0)=0
              AND o.source_kind IN ({source_marks}) AND {mode_clause}
        """), params).mappings().one()
    counts = {'all': row['total'], 'favorites': row['favorites'], 'unviewed': row['unviewed'], 'archived': row['archived']}
    home_cache.store(database, 'navigator:sidebar_counts', cache_key, counts)
    return counts


def bookmark_folder_tree(database, *, archive="active", favorite=False, unviewed=False, mode='', media='', bookmark_group=''):
    catalog = CatalogService(database)
    revision = catalog._browse_revision() if favorite or unviewed else catalog.catalog_revision()
    cache_context = revision, media, mode, archive, favorite, unviewed
    if bookmark_group:
        cache_context += (bookmark_group,)
    cached = home_cache.load(database, 'navigator:bookmark_tree', cache_context)
    if isinstance(cached, list):
        return cached
    mode_clause, mode_params = _mode_sql(database, mode, media, bookmark_group)
    with database.engine.connect() as conn:
        rows = conn.execute(text(f"""
            WITH RECURSIVE paths AS (
                SELECT DISTINCT o.catalog_item_id AS item_id,
                    json_extract(o.metadata_json,'$.folder_path') AS path
                FROM catalog_origins o JOIN catalog_items i ON i.id=o.catalog_item_id
                LEFT JOIN item_user_state us ON us.catalog_item_id=i.id
                WHERE o.source_kind='bookmarks' AND o.stale=0 AND i.is_deleted=0
                  AND COALESCE(us.hidden,0)=0 AND json_valid(o.metadata_json)
                  AND (:favorite=0 OR us.favorite=1) AND (:unviewed=0 OR COALESCE(us.open_count,0)=0)
                  AND {origin_archive_sql('o', archive)}
                  AND {mode_clause}
            ), prefixes(item_id,path,rest) AS (
                SELECT item_id,'',path||' / ' FROM paths WHERE path!=''
                UNION ALL
                SELECT item_id,
                    CASE WHEN path='' THEN substr(rest,1,instr(rest,' / ')-1)
                         ELSE path||' / '||substr(rest,1,instr(rest,' / ')-1) END,
                    substr(rest,instr(rest,' / ')+3)
                FROM prefixes WHERE instr(rest,' / ')>0
            )
            SELECT path,COUNT(DISTINCT item_id) AS count FROM prefixes
            WHERE path!='' GROUP BY path ORDER BY path COLLATE NOCASE
        """), {'favorite': favorite, 'unviewed': unviewed, **mode_params}).mappings().all()
    nodes = {row['path']: {'path': row['path'], 'name': row['path'].rsplit(' / ',1)[-1],
                          'count': row['count'], 'children': []} for row in rows}
    roots = []
    for path, node in nodes.items():
        parent = path.rpartition(' / ')[0]
        (nodes[parent]['children'] if parent in nodes else roots).append(node)
    def sort(values):
        values.sort(key=lambda node: (-node['count'], node['name'].casefold()))
        for node in values:
            sort(node['children'])
    sort(roots)
    home_cache.store(database, 'navigator:bookmark_tree', cache_context, roots)
    return roots


def source_folder_trees(database, query, *, eagle_allowed):
    """One indexed member scan, no recursive filesystem walk or per-folder API calls."""
    if query.mode == 'music' or query.bookmark_group:
        return [], [], False
    from urllib.parse import parse_qs, urlsplit
    from .folders import local_root, eagle_folders
    from src.file_handler.eagle_integration import _extract_folder_ids
    selected = [s for s in ('local', 'eagle') if s in query.sources and (s != 'eagle' or eagle_allowed)]
    if not selected:
        return [], [], False
    library, folders = eagle_folders(database) if 'eagle' in selected else ('', {})
    roots = {root: local_root(root) for root in ('external', 'internal')} if 'local' in selected else {}
    available = {root: base.is_dir() for root, base in roots.items() if base is not None}
    catalog = CatalogService(database)
    revision = catalog._browse_revision() if query.favorite or query.unviewed else catalog.catalog_revision()
    # Catalog membership and live source topology can change independently.
    cache_context = (revision, query.channel, query.mode, query.archive, query.favorite, query.unviewed,
                     selected, library, {key: (folder['name'], folder.get('parent_id'))
                                         for key, folder in folders.items()},
                     {root: (str(roots[root]), mounted) for root, mounted in available.items()})
    cached = home_cache.load(database, 'navigator:source_trees', cache_context)
    if isinstance(cached, list) and len(cached) == 2:
        return cached[0], cached[1], bool(folders)
    rows = []
    if query.archive != 'archived':
        media = query.channel if query.channel in MEDIA_CHANNELS else ''
        mode_clause, mode_params = _mode_sql(database, query.mode, media)
        # A channel has a selective media index. Resolve origins only after
        # selecting matching items, especially in image-heavy Eagle libraries.
        members = ("catalog_items i CROSS JOIN catalog_origins o ON o.catalog_item_id=i.id"
                   if media else
                   "catalog_origins o JOIN catalog_items i ON i.id=o.catalog_item_id")
        with database.engine.connect() as conn:
            rows = conn.execute(text(f"""SELECT o.catalog_item_id,o.source_kind,o.source_path,o.detail_uri,o.metadata_json
                FROM {members}
                LEFT JOIN item_user_state us ON us.catalog_item_id=i.id
                WHERE o.stale=0 AND i.is_deleted=0 AND COALESCE(us.hidden,0)=0
                  AND o.source_kind IN ('local','eagle')
                  AND ((:local=1 AND o.source_kind='local' AND o.source_path IS NOT NULL AND o.source_path!='')
                       OR (:eagle=1 AND o.source_kind='eagle'))
                  AND (:favorite=0 OR us.favorite=1) AND (:unviewed=0 OR COALESCE(us.open_count,0)=0)
                  AND {mode_clause}
            """), {'favorite': query.favorite, 'unviewed': query.unviewed,
                       'local':'local' in selected,'eagle':'eagle' in selected, **mode_params}).mappings().all()
    local, eagle = {}, {}
    for key, value in folders.items():
        eagle[key] = {'key': f'eagle_tree:{library}:{key}', 'name': value['name'],
                      'parent': value.get('parent_id'), 'children': [], 'members': set()}
    for root, mounted in available.items():
        key = f'local_folder:{root}:'
        name = roots[root].name or root
        if roots['external'] == roots['internal']:
            name += '（外部）' if root == 'external' else '（內部）'
        local[key] = {'key': key, 'name': name, 'parent': None, 'children': [],
                      'members': set(), 'root': root, 'path': '', 'available': mounted}
    for row in rows:
        if row['source_kind'] == 'eagle' and 'eagle' in selected:
            from .query import _json
            metadata = _json(row['metadata_json'], {})
            folder_ids = ([metadata['folder_id']] if query.channel == 'album' and metadata.get('source_object') == 'folder' and metadata.get('folder_id')
                          else _extract_folder_ids(metadata.get('folders')))
            for key in folder_ids:
                seen = set()
                while key in eagle and key not in seen:
                    seen.add(key)
                    eagle[key]['members'].add(row['catalog_item_id'])
                    key = eagle[key]['parent']
        elif row['source_kind'] == 'local' and 'local' in selected:
            root = 'internal' if parse_qs(urlsplit(row['detail_uri'] or '').query).get('src') == ['internal'] else 'external'
            if f'local_folder:{root}:' not in local:
                continue
            parent = None
            relative = str(row['source_path'] or '').replace('\\', '/')
            if relative.startswith('/'):
                continue
            parts = relative.split('/')[:-1]
            if any(part in {'.', '..'} for part in parts):
                continue
            for depth in range(len(parts) + 1):
                path = '/'.join(parts[:depth])
                key = f'local_folder:{root}:{path}'
                node = local.setdefault(key, {'key': key, 'name': parts[depth-1] if depth else root,
                    'parent': parent, 'root': root, 'path': path, 'children': [], 'members': set(), 'available': True})
                node['members'].add(row['catalog_item_id'])
                parent = key
    def assemble(nodes):
        roots = []
        parents = {key: node['parent'] for key, node in nodes.items()}
        for key, node in nodes.items():
            node['count'] = len(node.pop('members'))
            if query.channel and node['count'] == 0:
                continue
            if query.mode and node['count'] == 0 and (node.get('root') is None or query.mode != 'general'):
                continue
            parent = node.pop('parent')
            # Break malformed source cycles without recursively rendering them.
            seen = {key}
            cursor = parent
            while cursor in nodes and cursor not in seen:
                seen.add(cursor)
                cursor = parents[cursor]
            if cursor in seen:
                continue
            (nodes[parent]['children'] if parent in nodes else roots).append(node)
        def sort(branch):
            branch.sort(key=lambda n: n['name'].casefold())
            for node in branch:
                sort(node['children'])
        sort(roots)
        return roots
    trees = assemble(local), assemble(eagle)
    home_cache.store(database, 'navigator:source_trees', cache_context, trees)
    return *trees, bool(folders)


def sidebar_context(database, query, *, eagle_allowed, defer=False, section=None):
    from dataclasses import replace
    from flask import request, url_for
    from src.flowinone.web.browse_sources import explicit_sources
    from .blueprint import _navigator_url
    from .query import CatalogQuery
    media = query.channel if query.channel in MEDIA_CHANNELS else ''
    with home_cache.on_demand():
        counts = library_counts(database, query.sources, eagle_allowed=eagle_allowed, mode=query.mode,
                                media=media, cached_only=defer, bookmark_group=query.bookmark_group) if section is None else {}
    ranges = []
    selected = ('archived' if query.archive == 'archived' else 'favorites' if query.favorite else 'unviewed' if query.unviewed else 'all')
    for key, label, flags in [('all','全部' + CHANNEL_LABELS[media] if media else '全部收藏',{}), ('favorites','我的最愛',{'favorite':True}),
                              ('unviewed','尚未瀏覽',{'unviewed':True}), ('archived','已封存書籤',{'archive':'archived'})]:
        destination = CatalogQuery.create(sources=query.sources, mode=query.mode, channel=query.channel, limit=query.limit, bookmark_group=query.bookmark_group, **flags)
        ranges.append({'key':key, 'label':label, 'count':counts.get(key), 'url':_navigator_url(destination),
                       'active': request.endpoint == 'catalog.navigator_page' and selected == key and not query.folder and not query.target})
    with home_cache.on_demand():
        bookmarks = bookmark_folder_tree(database, archive=query.archive, favorite=query.favorite, unviewed=query.unviewed,
                                         mode=query.mode, media=media, bookmark_group=query.bookmark_group) if not defer and section in (None, 'bookmarks') and 'bookmarks' in query.sources else []
        tree_query = replace(query, sources=(section,)) if section else query
        local, eagle, eagle_ready = source_folder_trees(
            database, tree_query, eagle_allowed=eagle_allowed,
        ) if not defer and section != 'bookmarks' else ([], [], False)

    sources = explicit_sources()

    def decorate(nodes, source, ancestors=()):
        for node in nodes:
            if source == 'bookmarks':
                node['key'] = 'bookmarks:' + node['path']
                active = query.folder == node['path']
                expanded = active or query.folder.startswith(node['path']+' / ')
            else:
                active = query.target == node['key']
                expanded = active
            values = query.public_dict()
            values.update(folder=node['path'] if source == 'bookmarks' else '', target='' if source == 'bookmarks' else node['key'], cursor='')
            if source == 'eagle' and request.blueprint == 'eagle':
                # Stay in the management tree instead of entering a mode-filtered gallery.
                url = url_for('eagle.view_eagle_folder', eagle_folder_id=node['key'].split(':', 2)[2],
                              source=sources)
            else:
                url = _navigator_url(CatalogQuery.create(**values))
            path = ' / '.join((*ancestors, node['name']))
            node.update(url=url, active=active, expanded=expanded, display_path=path, search=path.casefold())
            if source == 'local' and query.archive != 'archived':
                node['load_url'] = local_load_url(query,node['root'],node['path'])
            decorate(node['children'], source, (*ancestors, node['name']))
            node['expanded'] = expanded or any(child['expanded'] for child in node['children']) or (
                not ancestors and source in {'local','bookmarks'})
    sections = []
    for source,label,nodes in [('bookmarks','書籤資料夾',bookmarks),('eagle','Eagle 資料夾',eagle),('local','本機資料夾',local)]:
        if source not in query.sources or section not in (None, source):
            continue
        decorate(nodes,source)
        note = ''
        if source != 'bookmarks' and query.archive=='archived':
            note = '封存範圍僅支援 Chrome 書籤。'
            nodes = []
        elif source == 'eagle' and (not eagle_allowed or not (defer or eagle_ready)):
            note = 'Eagle 未連線或資源庫不符，其他來源仍可瀏覽。'
        sections.append({'key':source,'label':label,'nodes':nodes,'note':note,
                         'deferred':defer and not note})
    return {'workbench_nav': ranges, 'workbench_sections': sections, 'workbench_query':query}
