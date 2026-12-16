"""Inventory scope and SQLite-enforced read-only access."""
import pytest
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from src.flowinone.catalog.home_inventory import inventory, readonly_database
from src.flowinone.catalog.sync import CatalogSyncService
from src.flowinone.resource_library.database import ResourceDatabase


def test_inventory_folds_only_visible_parents_and_never_writes(tmp_path, automatic_eagle):
    path = tmp_path / 'inventory.sqlite3'
    db = ResourceDatabase(path)
    sync = CatalogSyncService(db)
    with db.write_transaction() as conn:
        ids = {}
        for key, kind, source, mode in [('album','album','eagle','nsfw'), ('page','image','eagle','nsfw'),
            ('independent','image','eagle','nsfw'), ('other','video','eagle','music'), ('local','video','local','nsfw')]:
            ids[key] = sync._upsert(conn, identity_key=key, source_kind=source, source_key=key,
                item_type=kind, title=key, tags=[(mode,source)])
        conn.execute(text('INSERT INTO catalog_album_members VALUES(:a,:m)'), {'a':ids['album'],'m':ids['page']})
    with readonly_database(path) as reader:
        report = inventory(reader)
        assert report['indexed_items_in_browse_scope'] == 3
        assert report['works'] == {'album':1,'image':1}
        assert report['folded_members'] == 1
        with reader.engine.connect() as conn:
            with pytest.raises(OperationalError, match='readonly'):
                conn.execute(text('DELETE FROM catalog_items'))
    with db.write_transaction() as conn:
        conn.execute(text('INSERT INTO item_user_state(catalog_item_id,hidden,updated_at) VALUES(:id,1,:now)'),
                     {'id':ids['album'], 'now':'2026-11-06'})
    with readonly_database(path) as reader:
        report = inventory(reader)
        assert report['works'] == {'image':2}
        assert report['folded_members'] == 0
