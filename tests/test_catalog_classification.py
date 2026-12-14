"""Classification is source preserving and user overrides survive reimports."""
import json

import pytest
from sqlalchemy import text

from src.flowinone.catalog.classification import (
    ClassificationService, import_metadata, own_fields, parse_description,
)
from src.flowinone.catalog.sync import CatalogSyncService
from src.flowinone.resource_library.database import ResourceDatabase


@pytest.fixture
def classified(tmp_path):
    db = ResourceDatabase(tmp_path / 'classification.db')
    with db.write_transaction() as conn:
        item = CatalogSyncService(db)._upsert(conn, identity_key='test:one', source_kind='local',
            source_key='one', item_type='image', title='One')
    yield db, ClassificationService(db), item
    db.engine.dispose()


def test_labelled_json_html_and_unrecognized_are_preserved(classified):
    db, _, _ = classified
    with db.engine.connect() as conn:
        for raw in ['出演者：甲、乙\n國家：日本\n有無碼：uncensored\n編號：ABC',
                    '<dl><dt>出演者</dt><dd>甲、乙</dd><dt>國家</dt><dd>日本</dd><dt>有無碼</dt><dd>uncensored</dd><dt>編號</dt><dd>ABC</dd></dl>',
                    json.dumps({'出演者': ['甲', '乙'], '國家': '日本', '有無碼': 'uncensored', '編號': 'ABC'})]:
            parsed, unknown = parse_description(conn, raw, 'https://example.com/work')
            assert parsed == {'people': ['甲', '乙'], 'country': ['日本'], 'censorship': ['無碼']}
            assert unknown['編號'] == 'ABC'
        assert parse_description(conn, 'An uncensored work set in Japan', '')[0] == {}
        assert parse_description(conn, '有無碼：maybe', '')[0] == {}
        assert parse_description(conn, 'https://example.com/work', '') == ({}, {})
        assert parse_description(conn, 'photo.jpg', '') == ({}, {})
        assert parse_description(conn, '{"country":null,"models":[]}', '') == ({}, {})
        assert parse_description(conn, '國家：\n人物：', '') == ({}, {})


def test_existing_crawler_envelopes_typed_tags_and_absent_facts(classified):
    db, _, _ = classified
    with db.engine.connect() as conn:
        gallery = {'sourceSite': 'Gallery', 'models': ['人物甲', '人物乙'],
                   'categories': ['Japanese', 'Photography'], 'tags': ['Outdoor']}
        parsed, _ = parse_description(conn, json.dumps(gallery), '')
        assert parsed['people'] == ['人物甲', '人物乙']
        assert parsed['topics'] == ['Japanese', 'Photography', 'Outdoor']
        assert 'country' not in parsed and 'censorship' not in parsed
        envelope = {'metadata': {'celebrities': [{'name': '人物甲'}],
            'tagDetails': [{'type': 'performer', 'name': '人物乙'}, {'type': 'tag', 'name': 'Outdoor'}],
            'isCensored': False, 'country': '日本', 'other': {'code': 'ABC'}}}
        parsed, unknown = parse_description(conn, json.dumps(envelope), '')
        assert parsed == {'people': ['人物甲', '人物乙'], 'topics': ['Outdoor'], 'censorship': ['無碼'], 'country': ['日本']}
        assert unknown['metadata.other.code'] == 'ABC'
        assert parse_description(conn, '{"models":["Doe, Jane"]}', '')[0]['people'] == ['Doe, Jane']


def test_eagle_video_refresh_preserves_existing_fields_and_404_is_note_only(classified):
    db, service, item = classified
    service.update(item, {"people": ["手動人物"]}, tags=["手動標籤"])
    url = "https://example.com/video/1"
    original = "國家：日本\n有無碼：有碼"
    refresh = json.dumps({"metadata": {"fieldCoverage": {"version": 1, "statuses": {
        "country": "found", "censorship": "found", "people": "found", "uploader_account": "found",
    }, "values": {"country": ["台灣"], "censorship": ["無碼"], "people": ["來源人物"],
                   "uploader_account": {"kind": "id", "value": "23"}}}}})
    missing = json.dumps({"metadata": {"sourceStatus": "http_404", "fieldCoverage": {"version": 1}}})
    with db.write_transaction() as conn:
        import_metadata(conn, item, source="eagle:one", description=original, url=url)
        import_metadata(conn, item, source="eagle-refresh:one", description=refresh, url=url)
        before = own_fields(conn, [item])[item]
        assert set(before["country"]["values"]) == {"日本", "台灣"}
        assert before["censorship"]["values"] == ["有碼"]
        assert before["people"]["values"] == ["手動人物"]
        assert before["uploader_account"]["values"] == ["example.com:id:23"]
        import_metadata(conn, item, source="eagle:one", description=missing, url=url)
        assert own_fields(conn, [item])[item] == before
        assert dict(conn.execute(text("SELECT source,raw_description FROM catalog_metadata_inputs")).all()) == {
            "eagle:one": original, "eagle-refresh:one": refresh, "eagle-refresh-404:one": missing,
        }
        assert conn.execute(text("SELECT count(*) FROM catalog_item_tags WHERE source='user'")).scalar() == 1


def test_user_values_empty_override_and_reset_survive_source_changes(classified):
    db, service, item = classified
    with db.write_transaction() as conn:
        import_metadata(conn, item, source='eagle:one', description='國家：日本\n有無碼：有碼')
    service.update(item, {'country': ['台灣'], 'censorship': []})
    with db.write_transaction() as conn:
        import_metadata(conn, item, source='eagle:one', description='國家：美國\n有無碼：無碼')
        actual = own_fields(conn, [item])[item]
        assert actual['country']['values'] == ['台灣']
        assert actual['censorship']['values'] == []
        assert conn.execute(text('SELECT raw_description FROM catalog_metadata_inputs')).scalar() == '國家：美國\n有無碼：無碼'
    service.update(item, {}, reset=['country', 'censorship'])
    with db.engine.connect() as conn:
        assert own_fields(conn, [item])[item]['country']['values'] == ['美國']


def test_exact_site_mapping_reparses_without_touching_user_values(classified):
    db, service, item = classified
    service.save_field('series', '系列', 'text', [])
    with db.write_transaction() as conn:
        import_metadata(conn, item, source='eagle:one', description='Actors：Alpha\nCode：S01', url='https://www.example.com/a')
    service.save_mapping('example.com', 'Code', 'series')
    service.update(item, {'series': ['手動']})
    service.save_mapping('example.com', 'Actors', 'series')
    with db.engine.connect() as conn:
        fields = own_fields(conn, [item])[item]
        assert fields['series']['values'] == ['手動']
        assert 'people' not in fields
    service.delete_mapping('example.com', 'Actors')
    with db.engine.connect() as conn:
        assert own_fields(conn, [item])[item]['people']['values'] == ['Alpha']


def test_invalid_bulk_update_is_atomic_and_unknown_stays_unknown(classified):
    db, service, item = classified
    with pytest.raises(ValueError):
        service.update(item, {'people': ['甲'], 'censorship': ['maybe']})
    with db.engine.connect() as conn:
        assert own_fields(conn, [item]) == {}
    with pytest.raises(ValueError):
        service.save_field('bad-key', 'Invalid', 'multi', [])
    with pytest.raises(ValueError):
        service.save_field('censorship', 'Changed', 'multi', [])
    with pytest.raises(ValueError):
        service.update(item, {'people': ['不該儲存']}, tags=[1])
    with db.engine.connect() as conn:
        assert own_fields(conn, [item]) == {}


def test_upgrade_rebuilds_membership_from_index_without_eagle_and_keeps_user_state(tmp_path):
    import sqlite3
    from alembic import command
    from src.flowinone.resource_library.database import _alembic_config
    path = tmp_path / 'previous.db'
    command.upgrade(_alembic_config(path), '0015_bookmark_archives')
    with sqlite3.connect(path) as conn:
        for item, kind in [('album', 'album'), ('image', 'image'), ('video', 'video')]:
            conn.execute('INSERT INTO catalog_items(id,identity_key,item_type,title,indexed_at,description) VALUES(?,?,?,?,?,?)',
                         (item, item, kind, item, '2026-10-21', '國家：日本'))
            conn.execute('INSERT INTO catalog_origins(id,catalog_item_id,source_kind,source_key,metadata_json,last_seen_at) VALUES(?,?,?,?,?,?)',
                         (item, item, 'eagle', 'folder:library:work' if kind == 'album' else item,
                          json.dumps({'folder_id': 'work'} if kind == 'album' else {'folders': ['work']}), '2026-10-21'))
        conn.execute("INSERT INTO item_user_state(catalog_item_id,favorite,updated_at) VALUES('album',1,'2026-10-21')")
    db = ResourceDatabase(path)
    with db.engine.connect() as conn:
        assert set(conn.execute(text('SELECT album_id,member_id FROM catalog_album_members')).all()) == {('album', 'image'), ('album', 'video')}
        assert conn.execute(text("SELECT favorite FROM item_user_state WHERE catalog_item_id='album'")).scalar() == 1
    assert ClassificationService(db).reparse() == 3
    with db.engine.connect() as conn:
        assert own_fields(conn, ['image'])['image']['country']['values'] == ['日本']
    db.engine.dispose()


def test_multiple_album_conflicts_stale_parents_and_same_member_filters(classified):
    from src.flowinone.catalog.classification import describe_many
    from src.flowinone.catalog.inventory import InventoryService
    db, service, _ = classified
    ids = {}
    with db.write_transaction() as conn:
        sync = CatalogSyncService(db)
        for key, kind, raw in [('a', 'album', '有無碼：有碼'), ('b', 'album', '有無碼：無碼'),
                                ('one', 'image', '國家：日本'), ('two', 'image', '國家：台灣')]:
            ids[key] = sync._upsert(conn, identity_key=key, source_kind='eagle', source_key=key,
                                    title=key, item_type=kind, description=raw)
        conn.execute(text('INSERT INTO catalog_album_members VALUES(:album,:member)'),
                     [{'album': ids[a], 'member': ids[m]} for a, m in [('a', 'one'), ('b', 'one'), ('a', 'two')]])
        info = describe_many(conn, [ids['one']])[ids['one']]
        assert info['inherited']['censorship']['conflict']
    inventory = InventoryService(db)
    matches = inventory.overview({'attribute': ['censorship=有碼']})['items']
    assert {row['id'] for row in matches} == {ids['a'], ids['two']}
    with db.write_transaction() as conn:
        conn.execute(text("UPDATE catalog_origins SET stale=1 WHERE source_key='b'"))
    assert ids['one'] in {row['id'] for row in inventory.overview({'attribute': ['censorship=有碼']})['items']}
    service.update(ids['one'], {'censorship': ['無碼']})
    service.update(ids['two'], {'censorship': ['有碼']})
    assert inventory.overview({'type': 'album', 'attribute': ['country=日本', 'censorship=有碼'], 'attribute_scope': 'members'})['total'] == 0
    assert inventory.overview({'type': 'album', 'attribute': ['country=日本', 'censorship=無碼'], 'attribute_scope': 'members'})['total'] == 1
