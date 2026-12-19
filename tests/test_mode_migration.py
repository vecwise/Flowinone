"""Upgrade a populated 0046 database, preserving user text and foreign keys."""
import json

from alembic import command
from sqlalchemy import create_engine

from src.flowinone.catalog.modes import ModeService
from src.flowinone.resource_library.database import _alembic_config, sqlite_url


def test_general_nsfw_upgrade_round_trip(tmp_path):
    path = tmp_path / 'modes.db'
    config = _alembic_config(path)
    previous = '0046_navigator_scope'
    command.upgrade(config, previous)
    engine = create_engine(sqlite_url(path))
    rules = {'tags': ['h', 'mode:h'], 'folders': ['h'], 'domains': []}
    settings = {
        'browse_mode_rules': {'h': rules, 'music': rules},
        'navigator_folders': {'h': 'Root / h', 'music': 'Music'},
        'browse_mode_libraries': {'demo': 'non-h', 'second': 'h', 'third': 'auto'},
        'navigation_entries': [{'key': 'non-h', 'mode': 'non-h', 'name': 'non-H'},
                               {'key': 'custom-1', 'mode': 'h', 'name': 'h', 'group': 'non-h'}],
    }
    query = {'q': 'h', 'tags': ['non-h'], 'mode': 'non-h', 'channel': 'non-h', 'target': 'collection:non-h-all',
             'attribute': ['browse_mode=non-H', 'people=H']}
    with engine.begin() as conn:
        sql = conn.exec_driver_sql
        sql("""INSERT INTO catalog_items(id,identity_key,item_type,title,indexed_at,browse_mode)
            VALUES('a','a','image','H','now','h'),('b','b','image','non-H','now','non-h')""")
        sql("""INSERT INTO catalog_field_values VALUES
            ('a','browse_mode','user','["H"]','now'),('b','browse_mode','user','["non-H"]','now')""")
        sql("""INSERT INTO catalog_origins(id,catalog_item_id,source_kind,source_key,metadata_json,last_seen_at)
            VALUES('one','a','local','a','{"browse_mode":"h","title":"h"}','now')""")
        sql("""INSERT INTO smart_collections VALUES('custom-1','non-H','h','h',
            '{"filters":{"attribute":["browse_mode=H"]},"tags":["non-h"]}','now','now')""")
        sql("""INSERT INTO collection_home_preferences
            (entry_key,mode,label,pinned,cover_item_id,saved_collection_key,visit_count,updated_at)
            VALUES('auto-h-123','h','h',1,'a','custom-1',7,'now')""")
        sql("""INSERT INTO catalog_preference_feedback VALUES
            ('h','a',1,'{"words":["h"],"tags":[]}','now'),('non-h','a',-1,'{}','now')""")
        sql("INSERT INTO saved_catalog_searches VALUES('search','h',?,'sig',1,'now','now',NULL)",
            (json.dumps(query),))
        sql("INSERT INTO browse_sessions VALUES('tab',?,'sig','a','cursor',123,'active','now','now')",
            (json.dumps(query),))
        for key, value in settings.items():
            sql("INSERT OR REPLACE INTO runtime_state VALUES(?,'now',?)", (key, json.dumps(value)))
    for version in ('head', previous, 'head'):
        if version == 'head':
            command.upgrade(config, version)
        else:
            command.downgrade(config, version)
        with engine.begin() as conn:
            sql = conn.exec_driver_sql
            assert not sql('PRAGMA foreign_key_check').all()
            assert sql('PRAGMA integrity_check').scalar() == 'ok'
            if version == previous:
                assert sql('SELECT mode FROM smart_collections').scalar() == 'h'
                assert sql('SELECT saved_collection_key FROM collection_home_preferences').scalar() == 'custom-1'
                continue
            assert sql('SELECT title,browse_mode FROM catalog_items ORDER BY id').all() == [
                ('H', 'nsfw'), ('non-H', 'general')]
            assert json.loads(sql('SELECT rules_json FROM smart_collections').scalar()) == {
                'filters': {'attribute': ['browse_mode=NSFW']}, 'tags': ['non-h']}
            assert sql('SELECT label,description,mode FROM smart_collections').one() == ('non-H', 'h', 'nsfw')
            assert sql("""SELECT entry_key,mode,label,pinned,cover_item_id,saved_collection_key,visit_count
                FROM collection_home_preferences""").one() == ('auto-nsfw-123', 'nsfw', 'h', 1, 'a', 'custom-1', 7)
            assert dict(sql('SELECT mode,value FROM catalog_preference_feedback').all()) == {'nsfw': 1, 'general': -1}
            assert sql("SELECT cursor,scroll_position,focused_item_id FROM browse_sessions").one() == ('cursor', 123, 'a')
            for table in ('saved_catalog_searches', 'browse_sessions'):
                assert json.loads(sql(f'SELECT query_json FROM {table}').scalar()) == {
                    **query, 'mode': 'general', 'channel': 'general', 'target': 'collection:general-all',
                    'attribute': ['browse_mode=General', 'people=H']}
            assert ModeService._load_rules(conn)['nsfw'] == rules
            assert ModeService._folders(conn) == {'nsfw': 'Root / h', 'music': 'Music'}
            state = {key: json.loads(raw) for key, raw in sql('SELECT component,metadata_json FROM runtime_state')}
            assert state['browse_mode_libraries'] == {'demo': 'general', 'second': 'nsfw', 'third': 'auto'}
            assert state['navigation_entries'] == [
                {'key': 'general', 'mode': 'general', 'name': 'General'},
                {'key': 'custom-1', 'mode': 'nsfw', 'name': 'h', 'group': 'non-h'}]
            assert json.loads(sql('SELECT metadata_json FROM catalog_origins').scalar()) == {'browse_mode': 'nsfw', 'title': 'h'}
            assert [json.loads(row[0]) for row in sql('SELECT values_json FROM catalog_field_values ORDER BY catalog_item_id')] == [
                ['NSFW'], ['General']]
            assert sql("SELECT dflt_value FROM pragma_table_info('catalog_items') WHERE name='browse_mode'").scalar() == "'general'"
    engine.dispose()


def test_local_nsfw_backfill_only_changes_active_local_items(tmp_path):
    path = tmp_path / 'local.db'
    config = _alembic_config(path)
    command.upgrade(config, '0047_general_nsfw')
    engine = create_engine(sqlite_url(path))
    with engine.begin() as conn:
        sql = conn.exec_driver_sql
        for key, source, stale in [('active', 'local', 0), ('old', 'local', 1), ('other', 'resources', 0)]:
            sql("""INSERT INTO catalog_items(id,identity_key,item_type,title,indexed_at)
                VALUES(?,?,'image','Example','now')""", (key, key))
            sql("""INSERT INTO catalog_origins(id,catalog_item_id,source_kind,source_key,stale,last_seen_at)
                VALUES(?,?,?,?,?,'now')""", (key, key, source, key, stale))
        sql("DELETE FROM catalog_browse_mode_dirty")
    command.upgrade(config, 'head')
    with engine.connect() as conn:
        assert dict(conn.exec_driver_sql("SELECT id,browse_mode FROM catalog_items").all()) == {
            'active': 'nsfw', 'old': 'general', 'other': 'general'}
    engine.dispose()


def test_existing_bookmarks_reclassified_by_domain_on_upgrade(tmp_path):
    from src.flowinone.catalog.modes import DEFAULT_RULES

    path = tmp_path / 'bookmarks.db'
    config = _alembic_config(path)
    command.upgrade(config, '0048_local_nsfw')
    engine = create_engine(sqlite_url(path))
    rules = {**DEFAULT_RULES, 'nsfw': {**DEFAULT_RULES['nsfw'], 'domains': ['listed.example']}}
    with engine.begin() as conn:
        sql = conn.exec_driver_sql
        sql("INSERT OR REPLACE INTO runtime_state VALUES('browse_mode_rules','now',?)", (json.dumps(rules),))
        for key, host, folder, stale in [('match', 'listed.example', 'Work', 0),
                                         ('folder', 'other.example', 'Work / hin', 0),
                                         ('other', 'other.example', 'Work', 0),
                                         ('stale', 'listed.example', 'Work', 1)]:
            sql("""INSERT INTO catalog_items(id,identity_key,item_type,title,indexed_at)
                VALUES(?,?,'bookmark','Example','now')""", (key, key))
            sql("""INSERT INTO catalog_origins(id,catalog_item_id,source_kind,source_key,original_url,
                metadata_json,stale,last_seen_at) VALUES(?,?,'bookmarks',?,?,?,?,'now')""",
                (key, key, key, 'https://' + host, json.dumps({'folder_path': folder}), stale))
        sql("DELETE FROM catalog_browse_mode_dirty")
    command.upgrade(config, 'head')
    with engine.connect() as conn:
        assert dict(conn.exec_driver_sql("SELECT id,browse_mode FROM catalog_items").all()) == {
            'match': 'nsfw', 'folder': 'nsfw', 'other': 'general', 'stale': 'general'}
        assert conn.exec_driver_sql("SELECT count(*) FROM catalog_browse_mode_dirty").scalar() == 0
    engine.dispose()
