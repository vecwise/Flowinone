"""Opening a single Eagle album must not scale with unrelated assets."""

from statistics import median
from time import perf_counter

import pytest
from sqlalchemy import event, text

from src.flowinone.catalog.albums import album_content_query

from test_eagle_albums import TITLE, album, albums


def _membership_work(catalog, signature):
    """Count SQLite instructions in blocks of 100, independent of host speed."""
    query = album_content_query(signature, 'work', mode='general', item_type='image')
    sql, params = catalog.membership_query(query)
    blocks = 0

    def progress():
        nonlocal blocks
        blocks += 1
        return 0

    with catalog.database.engine.connect() as conn:
        sqlite = conn.connection.driver_connection
        sqlite.set_progress_handler(progress, 100)
        try:
            ids = set(conn.execute(text(sql), params).scalars())
        finally:
            sqlite.set_progress_handler(None, 0)
    return ids, blocks


@pytest.mark.performance
def test_open_album_in_large_library(albums):
    _, client, db, _, catalog, _, _, _, signature, _ = albums
    book = album(catalog)['id']
    pages, small_work = _membership_work(catalog, signature)
    assert len(pages) == 100
    _add_unrelated(db, signature)

    statements = []

    def record(conn, cursor, sql, params, context, many):
        statements.append(' '.join(sql.lower().split()))

    event.listen(db.engine, 'before_cursor_execute', record)
    elapsed = []
    try:
        for _ in range(6):
            start = perf_counter()
            response = client.get(f'/albums/{book}/?mode=general&source=eagle&source=bookmarks')
            elapsed.append(round((perf_counter() - start) * 1000, 1))
            assert response.status_code == 200
            assert TITLE in response.text and '1.jpg' in response.text
    finally:
        event.remove(db.engine, 'before_cursor_execute', record)
    print(f'album 50k cold={elapsed[0]}ms warm median={median(elapsed[1:])}ms samples={elapsed}')
    start = perf_counter()
    original = client.get(f'/albums/{book}/original?mode=general')
    print(f'original API={(perf_counter() - start) * 1000:.1f}ms')
    assert original.status_code == 200 and original.json == {'url': None}
    large_pages, large_work = _membership_work(catalog, signature)
    print(f"membership instruction blocks: small={small_work} large={large_work}")
    assert large_pages == pages
    assert large_work <= small_work * 2
    forbidden = ['json_each(case when json_valid(bo.metadata_json)', 'source_key=? or source_path=?',
                 'select i.title,o.metadata_json from catalog_origins',
                 'n.raw_description as note', 'with folders as (']
    domains = [sql for sql in statements if 'with member_domains as materialized' in sql]
    assert domains and all('membership.album_id=?' in sql for sql in domains)
    assert not [pattern for pattern in forbidden if any(pattern in sql for sql in statements)]


def _add_unrelated(db, signature):
    now = '2026-10-01'
    with db.engine.begin() as conn:
        conn.exec_driver_sql("""
            WITH RECURSIVE seq(n) AS (VALUES(1) UNION ALL SELECT n+1 FROM seq WHERE n<50000)
            INSERT INTO catalog_items(id,identity_key,item_type,title,indexed_at,captured_at,availability,metadata_json)
            SELECT 'other-'||n,'other-'||n,CASE WHEN n%10=0 THEN 'album' ELSE 'image' END,
                   'Other',?,?,'available','{}' FROM seq
        """, (now, now))
        conn.exec_driver_sql("""
            INSERT INTO catalog_origins(id,catalog_item_id,source_kind,source_key,last_seen_at,metadata_json)
            SELECT id,id,'eagle',CASE WHEN item_type='album' THEN ?||id ELSE id END,?,
                CASE WHEN item_type='album' THEN json_object('source_object','folder','folder_id',id)
                     ELSE json_object('folders',json_array('other-'||((CAST(substr(id,7) AS INTEGER)+9)/10*10))) END
            FROM catalog_items WHERE id LIKE 'other-%'
        """, (f'folder:{signature}:', now))
        conn.exec_driver_sql("""
            INSERT INTO catalog_album_members
            SELECT json_extract(metadata_json,'$.folders[0]'),id FROM catalog_origins
            WHERE id LIKE 'other-%' AND json_type(metadata_json,'$.folders')='array'
        """)

@pytest.mark.performance
def test_single_video_removal_does_not_scan_unrelated_assets(albums):
    _, _, db, sync, _, _, _, _, signature, _ = albums
    small_projection = _remove_work(db, signature, 'video')
    assert sync.sync(['eagle'])['eagle']['status'] == 'complete'
    _add_unrelated(db, signature)
    large_projection = _remove_work(db, signature, 'video')
    print(f'removal instruction blocks: small={small_projection} large={large_projection}')
    assert large_projection <= small_projection * 2
    with db.engine.connect() as conn:
        assert conn.scalar(text("SELECT stale FROM catalog_origins WHERE source_key='video'")) == 1


def _remove_work(db, signature, key):
    from src.flowinone.web.eagle_trash import _project_changes
    blocks = 0

    def progress():
        nonlocal blocks
        blocks += 1
        return 0

    def start(conn):
        conn.connection.driver_connection.set_progress_handler(progress, 100)

    def stop(conn):
        conn.connection.driver_connection.set_progress_handler(None, 0)

    event.listen(db.engine, 'begin', start)
    event.listen(db.engine, 'commit', stop)
    event.listen(db.engine, 'rollback', stop)
    try:
        before = perf_counter()
        _project_changes(db, signature, {key: None})
        print(f'{key} local removal={(perf_counter() - before) * 1000:.1f}ms')
    finally:
        event.remove(db.engine, 'begin', start)
        event.remove(db.engine, 'commit', stop)
        event.remove(db.engine, 'rollback', stop)
    return blocks
