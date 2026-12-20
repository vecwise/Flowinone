import sqlite3

from alembic import command
import pytest

from src.flowinone.resource_library.database import _alembic_config


def test_directory_upgrade_keeps_custom_studio_and_person_links(tmp_path):
    path = tmp_path / 'previous.db'
    config = _alembic_config(path)
    command.upgrade(config, '0049_bookmark_domains')
    with sqlite3.connect(path) as conn:
        conn.execute("INSERT INTO catalog_fields VALUES ('studio','Original','text','[]')")
        conn.execute("INSERT INTO people VALUES ('id','Demo','named','{}','now','now')")
        conn.execute("INSERT INTO catalog_items(id,identity_key,item_type,title,indexed_at) VALUES ('a','a','image','A','now')")
        conn.execute("INSERT INTO item_people VALUES ('a','id',1,'user','now')")
    command.upgrade(config, 'head')
    with sqlite3.connect(path) as conn:
        assert conn.execute("SELECT label,kind FROM catalog_fields WHERE key='studio'").fetchone() == ('Original','text')
        assert conn.execute('SELECT catalog_item_id,person_id FROM item_people').fetchall() == [('a','id')]
        conn.execute("INSERT INTO manual_collections VALUES ('m','general','Example','','now')")
        conn.execute("INSERT INTO manual_collection_items VALUES ('m','a',1)")
        assert not conn.execute('PRAGMA foreign_key_check').fetchall()
    with pytest.raises(RuntimeError, match='collection choices'):
        command.downgrade(config, '0049_bookmark_domains')
    with sqlite3.connect(path) as conn:
        assert conn.execute('SELECT item_id FROM manual_collection_items').fetchall() == [('a',)]
