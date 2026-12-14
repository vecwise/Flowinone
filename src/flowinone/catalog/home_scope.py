"""One revision-bound metadata projection shared by discovery and its shelves."""
from collections import OrderedDict
from threading import RLock
from weakref import WeakKeyDictionary

from sqlalchemy import text
from .browse import CatalogService
from .media import media_category_sql
from .query import CATALOG_SOURCES, CatalogQuery

_SCOPES=WeakKeyDictionary()
_LOCK=RLock()


def _project_items(conn, sql, params):
    rows = conn.execute(text(f'''WITH members AS MATERIALIZED ({sql})
        SELECT i.id,i.item_type,({media_category_sql(reviewed=True)}) category,i.thumbnail_ref,
            COALESCE(i.captured_at,i.indexed_at) added_at
        FROM members m CROSS JOIN catalog_items i ON i.id=m.id'''), params).mappings()
    return {row['id']: dict(row) for row in rows}


def browse_scope(database, mode, sources=CATALOG_SOURCES, archive='active', *, candidate_ids=None):
    catalog=CatalogService(database)
    query=CatalogQuery.create(mode=mode,sources=sources,archive=archive)
    if candidate_ids is not None:
        if not candidate_ids:
            return {}, ()
        sql, params = catalog.membership_query(query, candidate_ids=candidate_ids)
        with database.engine.connect() as conn:
            scope = _project_items(conn, sql, params)
            edges = tuple(conn.execute(text('''
                SELECT album_id,member_id FROM json_each(:membership_candidates) candidate
                CROSS JOIN catalog_album_members a ON a.album_id=candidate.value
            '''), params))
        return scope, edges
    key=catalog._navigator_cache_context(query)
    with _LOCK:
        cache=_SCOPES.setdefault(database,OrderedDict())
        if key in cache:
            cache.move_to_end(key)
            return cache[key]
    sql,params=catalog.membership_query(query)
    if set(sources)!=set(CATALOG_SOURCES):
        # Source eligibility still comes from Catalog SQL. Reuse the expensive
        # media/metadata projection rather than decoding it once per source set.
        all_rows,edges=browse_scope(database,mode,CATALOG_SOURCES,archive)
        with database.engine.connect() as conn:
            ids=conn.execute(text(sql),params).scalars()
            scope={item:all_rows[item] for item in ids if item in all_rows}
    else:
        with database.engine.connect() as conn:
            scope = _project_items(conn, sql, params)
            edges=tuple(conn.execute(text('SELECT album_id,member_id FROM catalog_album_members')))
    with _LOCK:
        cache[key]=(scope,edges)
        while len(cache)>8:
            cache.popitem(last=False)
    return scope,edges
