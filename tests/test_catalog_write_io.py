"""Unchanged source observations preserve stored indexes and browse revisions."""

import pytest
from sqlalchemy import text

from src.file_handler import item_db
from src.file_handler.thumbnails.store import PRIORITY_MISSING, PRIORITY_VISIBLE, ThumbnailStore
from src.flowinone.catalog.albums import _members
from src.flowinone.catalog.browse import CatalogService
from src.flowinone.catalog.home_cache import publishing, store
from src.flowinone.catalog.sync import CatalogSyncService
from src.flowinone.resource_library.database import ResourceDatabase


def test_unchanged_local_sync_preserves_index_timestamps_and_revision(tmp_path, monkeypatch):
    root = tmp_path / "media"
    root.mkdir()
    (root / "photo.jpg").touch()
    monkeypatch.setattr(item_db, "ITEM_DB_PATH", str(tmp_path / "items.db"))
    monkeypatch.setattr(item_db, "DB_route_external", str(root))
    db = ResourceDatabase(tmp_path / "catalog.db")
    try:
        sync = CatalogSyncService(db)
        sync.refresh_sources(("local",), refresh_local_index=True)
        with db.write_transaction() as conn:
            conn.exec_driver_sql("UPDATE catalog_items SET indexed_at='original-index-time'")
            conn.exec_driver_sql("UPDATE catalog_origins SET last_seen_at='original-observation'")
        catalog = CatalogService(db)
        revision = catalog.catalog_revision()
        full = sync.sync(("local",))["local"]
        scoped = sync.refresh_sources(("local",), refresh_local_index=True, local_delta={
            "root": str(root), "paths": {"photo.jpg": False},
        })["local"]
        assert not full["data_changed"] and not scoped["data_changed"]
        assert catalog.catalog_revision() == revision
        with db.engine.connect() as conn:
            assert conn.exec_driver_sql("SELECT indexed_at FROM catalog_items").scalar_one() == 'original-index-time'
            assert conn.exec_driver_sql("SELECT last_seen_at FROM catalog_origins").scalar_one() == 'original-observation'
        (root / 'photo.jpg').unlink()
        result = sync.refresh_sources(("local",), refresh_local_index=True)["local"]
        assert result["data_changed"] and result["count"] == 0
        assert catalog.catalog_revision() != revision
    finally:
        db.dispose()


@pytest.mark.parametrize('ready', [False, True])
def test_repeated_bookmark_lookup_does_not_write_but_changes_and_priority_do(tmp_path, monkeypatch, ready):
    cache = ThumbnailStore(str(tmp_path / 'cache.db'), str(tmp_path / 'covers'))
    lookup = cache.register_bookmark('https://example.com/read', 'Read', {'folder_path': 'Work'},
                                     priority=PRIORITY_MISSING)
    if ready:
        image = tmp_path / 'cover.png'
        image.write_bytes(b'image')
        cache.record_thumbnail(lookup.media_id, str(image), provider='metadata', source_url=None, width=1, height=1)
    conn = cache.connect()
    monkeypatch.setattr(cache, 'connect', lambda: conn)
    try:
        before = conn.total_changes
        for _ in range(3):
            same = cache.register_bookmark('https://example.com/read', 'Read', {'folder_path': 'Work'},
                                            priority=PRIORITY_MISSING)
            assert same.media_id == lookup.media_id
        assert conn.total_changes == before
        cache.register_bookmark('https://example.com/read', 'Renamed', {'folder_path': 'Work'},
                                 priority=PRIORITY_MISSING)
        assert conn.execute('SELECT title FROM media_items').fetchone()[0] == 'Renamed'
        if not ready:
            assert not cache.enqueue_job(lookup.media_id, priority=PRIORITY_VISIBLE)
            assert conn.execute('SELECT priority FROM thumbnail_jobs').fetchone()[0] == PRIORITY_VISIBLE
    finally:
        conn.close()


def test_unchanged_album_members_and_prepared_home_payload_do_not_write(tmp_path):
    db = ResourceDatabase(tmp_path / 'albums.db')
    try:
        sync = CatalogSyncService(db)
        with db.write_transaction() as conn:
            album = sync._upsert(conn, identity_key='album', source_kind='eagle', source_key='folder:work',
                                 item_type='album', title='Work')
            ids = [sync._upsert(conn, identity_key=str(n), source_kind='eagle', source_key=str(n),
                                item_type='image', title=str(n)) for n in range(3)]
            _members(conn, album, ids[:2])
            native = conn.connection.driver_connection
            before = native.total_changes
            _members(conn, album, reversed(ids[:2]))
            assert native.total_changes == before
            _members(conn, album, ids[1:])
            assert set(conn.execute(text('SELECT member_id FROM catalog_album_members')).scalars()) == set(ids[1:])
        with publishing():
            store(db, 'test', ('revision',), {'count': 3})
            # Reuse the pool's connection so total_changes includes this publication.
            with db.engine.connect() as conn:
                native = conn.connection.driver_connection
            before = native.total_changes
            store(db, 'test', ('revision',), {'count': 3})
            assert native.total_changes == before
            store(db, 'test', ('revision',), {'count': 4})
            assert native.total_changes > before
    finally:
        db.dispose()
