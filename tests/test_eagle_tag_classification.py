"""Exact Eagle tag rules fill gaps without changing source or manual values."""
import json

import pytest
from sqlalchemy import text

from src.flowinone.catalog.classification import ClassificationService, describe_many, own_fields
from src.flowinone.catalog.inventory import InventoryService
from src.flowinone.catalog.sync import CatalogSyncService
from src.flowinone.catalog.tag_rules import classify_tags, description_tags
from src.flowinone.resource_library.database import ResourceDatabase


@pytest.mark.parametrize(('tags', 'expected'), [
    ([' 日本 ', 'JAPAN', 'Uncensored'], {'country': ['日本'], 'censorship': ['無碼']}),
    (['台湾', '有碼', 'censored'], {'country': ['台灣'], 'censorship': ['有碼']}),
    (['Hong   Kong', '無码'], {'country': ['香港'], 'censorship': ['無碼']}),
    (['韓國', '無修正'], {'country': ['韓國'], 'censorship': ['無碼']}),
    (['新加坡', 'Singapore'], {'country': ['新加坡']}),
    (['澳大利亚', 'Australia'], {'country': ['澳洲']}),
    (['台灣', 'singapore'], {'country': []}),
    (['Japanese', 'Asian', 'Russian', 'Korea', 'America', 'US'], {}),
    (['site:photo.test', 'photo', '日本人', 'japanese uncensored', '範例無修正動画', '無ˊ碼'], {}),
    (['Japan/Taiwan', 'not censored', 'uncensored footage', 'japanese-uncensored'], {}),
    (['日本', '台灣', 'censored', 'uncensored'], {'country': [], 'censorship': ['未知']}),
    ([], {}),
])
def test_exact_aliases_only(tags, expected):
    assert classify_tags(tags) == expected


def test_only_tag_containers_supply_rule_tokens():
    assert description_tags({'metadata.tags': ['日本'], 'metadata.tagDetails.tag': ['無碼'],
                             'metadata.tagDetails.performer': ['台灣'], 'description': '有碼',
                             'title': '美國', 'metadata.celebrities': ['韓國']}) == ['日本', '無碼']
    assert description_tags({'標籤': '日本、無碼', 'tags': ['Japan, Taiwan']}) == ['日本', '無碼', 'Japan, Taiwan']


@pytest.fixture
def tagged(tmp_path):
    db = ResourceDatabase(tmp_path / 'tags.db')
    sync = CatalogSyncService(db)

    def put(key, tags=(), description='', kind='image', source='eagle'):
        with db.write_transaction() as conn:
            previous = conn.execute(text('SELECT id FROM catalog_items WHERE identity_key=:key'), {'key': key}).scalar()
            if previous:
                conn.execute(text("DELETE FROM catalog_item_tags WHERE catalog_item_id=:id AND source='eagle'"), {'id': previous})
            return sync._upsert(conn, identity_key=key, source_kind=source, source_key=key,
                                title=key, item_type=kind, description=description,
                                tags=[(tag, 'eagle') for tag in tags])

    yield db, ClassificationService(db), put
    db.engine.dispose()


def test_saved_tags_backfill_and_explicit_fields_take_precedence(tagged):
    db, service, put = tagged
    native = put('native', ['日本', 'uncensored'])
    explicit = put('explicit', ['日本', 'uncensored'], '國家：台灣\n有無碼：有碼')
    unknown = put('unknown', ['日本', 'uncensored'], '國家：未知\n有無碼：未知')
    structured = put('structured', description=json.dumps({'metadata': {
        'categories': [{'name': 'Hong Kong'}], 'tagDetails': [{'type': 'tag', 'name': '無修正'}]}}))
    ambiguous = put('ambiguous', ['Japanese', 'site:photo.test'], json.dumps({'description': '日本 uncensored'}))
    local = put('local', ['日本', 'uncensored'], source='local')
    # Simulate existing data from an older parser; reparse uses saved tags alone.
    with db.write_transaction() as conn:
        conn.execute(text('DELETE FROM catalog_field_values'))
    assert service.reparse() == 5
    with db.engine.connect() as conn:
        actual = own_fields(conn, [native, explicit, unknown, structured, ambiguous, local])
        assert actual[native]['country']['values'] == ['日本']
        assert actual[native]['censorship']['values'] == ['無碼']
        assert actual[explicit]['country']['values'] == ['台灣']
        assert actual[explicit]['censorship']['values'] == ['有碼']
        assert actual[unknown]['country']['values'] == ['未知']
        assert actual[unknown]['censorship']['values'] == ['未知']
        assert actual[structured]['country']['values'] == ['香港']
        assert actual[structured]['censorship']['values'] == ['無碼']
        assert ambiguous not in actual and local not in actual


def test_manual_values_and_empty_overrides_survive_sync_and_reparse(tagged):
    db, service, put = tagged
    item = put('manual', ['日本', 'uncensored'])
    service.update(item, {'country': [], 'censorship': ['有碼']})
    with db.engine.connect() as conn:
        before = conn.execute(text("SELECT * FROM catalog_field_values WHERE source='user' ORDER BY field_key")).all()
    put('manual', ['台灣', '無修正'])
    service.reparse()
    with db.engine.connect() as conn:
        assert conn.execute(text("SELECT * FROM catalog_field_values WHERE source='user' ORDER BY field_key")).all() == before
        actual = own_fields(conn, [item])[item]
        assert actual['country']['values'] == []
        assert actual['censorship']['values'] == ['有碼']
    inventory = InventoryService(db)
    assert inventory.overview({'attribute': ['country=台灣']})['total'] == 0
    assert inventory.overview({'attribute': ['censorship=有碼']})['total'] == 1
    assert inventory.overview({'attribute': ['censorship=無碼']})['total'] == 0
    service.update(item, {}, reset=['country', 'censorship'])
    assert inventory.overview({'attribute': ['country=台灣', 'censorship=無碼']})['total'] == 1


def test_tag_removal_retracts_classification_and_reparse_is_repeatable(tagged):
    db, service, put = tagged
    item = put('removed', ['日本', 'uncensored'])
    service.reparse()
    with db.engine.connect() as conn:
        before = conn.execute(text('SELECT catalog_item_id,field_key,source,values_json FROM catalog_field_values ORDER BY field_key')).all()
    service.reparse()
    with db.engine.connect() as conn:
        assert conn.execute(text('SELECT catalog_item_id,field_key,source,values_json FROM catalog_field_values ORDER BY field_key')).all() == before
    put('removed', ['Japanese'])
    service.reparse()
    with db.engine.connect() as conn:
        assert own_fields(conn, [item]) == {}


def test_member_union_is_not_album_fact_and_conflicts_stay_unknown(tagged):
    db, service, put = tagged
    album = put('album', kind='album', description='國家：美國\n有無碼：有碼')
    first = put('first', ['日本', 'uncensored'])
    missing = put('missing', ['Japanese'])
    conflicting = put('conflicting', ['日本', '台灣', 'uncensored', 'censored'])
    with db.write_transaction() as conn:
        conn.execute(text('INSERT INTO catalog_album_members VALUES(:a,:m)'),
                     [{'a': album, 'm': m} for m in (first, missing, conflicting)])
        # Native album tags are different from the searchable union of members.
        conn.execute(text("INSERT INTO catalog_item_tags(catalog_item_id,tag_id,source,created_at) SELECT :a,tag_id,'eagle_folder_member',created_at FROM catalog_item_tags WHERE catalog_item_id=:m"), {'a': album, 'm': first})
    service.reparse()
    with db.engine.connect() as conn:
        data = describe_many(conn, [album, missing, conflicting])
        assert data[album]['own']['country']['values'] == ['美國']
        assert 'country' not in data[album]['common']
        assert data[missing]['inherited']['country']['values'] == ['美國']
        assert data[conflicting]['fields']['country']['values'] == []
        assert data[conflicting]['fields']['censorship']['values'] == ['未知']
        assert not data[conflicting]['inherited']
    put('album', kind='album')
    service.reparse()
    with db.engine.connect() as conn:
        assert describe_many(conn, [album])[album]['own'] == {}
    inventory = InventoryService(db)
    assert inventory.overview({'type': 'album', 'attribute': ['country=日本']})['total'] == 0
    assert inventory.overview({'type': 'album', 'attribute': ['country=日本', 'censorship=無碼'], 'attribute_scope': 'members'})['total'] == 1
    assert inventory.overview({'attribute': ['censorship=未知']})['total'] == 1
