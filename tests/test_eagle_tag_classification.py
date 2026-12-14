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
    (['台灣', 'singapore'], {'country': ['台灣', '新加坡']}),
    (['Japanese', 'Asian', 'Russian', 'Korea', 'America', 'US'], {}),
    (['site:photo.test', 'photo', '日本人', 'japanese uncensored', '範例無修正動画', '無ˊ碼'], {}),
    (['Japan/Taiwan', 'not censored', 'uncensored footage', 'japanese-uncensored'], {}),
    (['日本', '台灣', 'censored', 'uncensored'], {'country': ['日本', '台灣'], 'censorship': ['未知']}),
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


def test_member_union_is_not_album_fact_and_censorship_conflicts_stay_unknown(tagged):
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
        assert data[conflicting]['fields']['country']['values'] == ['日本', '台灣']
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


def test_multiple_countries_are_editable_searchable_and_common_by_intersection(tagged):
    db, service, put = tagged
    album = put('multi-album', kind='album')
    first = put('multi-first', ['Japan', '日本', 'Taiwan', 'taiwan'])
    second = put('multi-second', description=json.dumps({'tags': ['台灣', '日本', '新加坡']}))
    with db.write_transaction() as conn:
        conn.execute(text('INSERT INTO catalog_album_members VALUES(:a,:m)'),
                     [{'a': album, 'm': child} for child in (first, second)])
    service.reparse()
    with db.engine.connect() as conn:
        info = describe_many(conn, [album, first])[album]
        assert info['common']['country']['values'] == ['日本', '台灣']
        assert not info['common']['country']['conflict']
        assert info['member_fields']['country']['counts'] == {'日本': 2, '台灣': 2, '新加坡': 1}
    inventory = InventoryService(db)
    assert inventory.overview({'attribute': ['country=日本']})['total'] == 3
    assert inventory.overview({'attribute': ['country=台灣']})['total'] == 3
    assert inventory.overview({'attribute': ['country=日本', 'country=台灣']})['total'] == 3
    assert inventory.overview({'type': 'album', 'attribute': ['country=新加坡']})['total'] == 0
    service.update(first, {'country': ['馬來西亞', '越南']})
    with db.engine.connect() as conn:
        manual = conn.execute(text("SELECT * FROM catalog_field_values WHERE source='user'")).all()
    put('multi-first', ['日本', '台灣', '新加坡'])
    service.reparse()
    with db.engine.connect() as conn:
        assert conn.execute(text("SELECT * FROM catalog_field_values WHERE source='user'")).all() == manual
        assert own_fields(conn, [first])[first]['country']['values'] == ['馬來西亞', '越南']
        assert 'country' not in describe_many(conn, [album])[album]['common']
    assert inventory.overview({'attribute': ['country=馬來西亞', 'country=越南']})['total'] == 1


def test_keyword_search_resolves_common_and_inherited_album_classifications(tagged):
    from src.flowinone.catalog.browse import CatalogService
    from src.flowinone.catalog.query import CatalogQuery

    db, service, put = tagged
    album = put('Album notes', kind='album')
    first = put('Member one')
    second = put('Member two')
    service.update(album, {'people': ['Alex Lee']})
    for member in (first, second):
        service.update(member, {'country': ['日本']})
    with db.write_transaction() as conn:
        conn.execute(text('INSERT INTO catalog_album_members VALUES(:album,:member)'),
                     [{'album': album, 'member': member} for member in (first, second)])
    catalog = CatalogService(db, eagle_allowed=True)

    def matching(q, channel):
        query = CatalogQuery.create(q=q, channel=channel, sources=['eagle'])
        return {item['id'] for item in catalog.list(query, include_facets=False)['items']}

    assert matching('notes 日本 "Alex Lee"', 'album') == {album}
    assert matching('member Japan "Alex Lee"', '') == {first, second}
    service.update(first, {'country': [], 'people': []})
    assert matching('notes 日本 "Alex Lee"', 'album') == set()
    assert matching('member Japan "Alex Lee"', '') == {second}


def test_country_any_all_modes_share_inventory_catalog_and_query_roundtrip(tagged):
    from src.flowinone.catalog.browse import CatalogService
    from src.flowinone.catalog.query import CatalogQuery
    from src.flowinone.catalog.smart_collections import SmartCollectionService
    from src.flowinone.web.schemas import CatalogQueryInput
    db, _, put = tagged
    japan = put('japan', ['日本', 'censored'])
    taiwan = put('taiwan', ['台灣', 'uncensored'])
    both = put('both', ['日本', '台灣', 'uncensored'])
    put('unknown')
    attributes = ['country=日本', 'country=台灣']
    inventory, catalog = InventoryService(db), CatalogService(db)
    for mode, expected in [('any', {japan, taiwan, both}), ('all', {both})]:
        values = {'attribute': attributes, 'country_mode': mode}
        assert {item['id'] for item in inventory.overview(values)['items']} == expected
        query = CatalogQuery.create(**values)
        assert {item['id'] for item in catalog.list(query)['items']} == expected
        assert CatalogQuery.create(**query.public_dict()).country_mode == mode
        assert CatalogQuery.create(**CatalogQueryInput(**query.public_dict()).model_dump()).country_mode == mode
        rules = SmartCollectionService(db).from_query(query)
        assert SmartCollectionService.validate_rules(rules)['filters']['country_mode'] == mode
    assert CatalogQuery.create().country_mode == 'any'
    assert CatalogQuery.create(attribute=attributes).country_mode == 'all'  # Existing URLs retain AND.
    assert inventory.overview({'attribute': attributes})['total'] == 1
    assert inventory.overview({'attribute': [*attributes, 'censorship=無碼'], 'country_mode': 'any'})['total'] == 2
    any_query = CatalogQuery.create(attribute=attributes, country_mode='any')
    all_query = CatalogQuery.create(attribute=attributes, country_mode='all')
    assert any_query.signature() != all_query.signature()
    assert any_query.filter_signature() != all_query.filter_signature()


def test_country_any_keeps_other_attributes_on_same_album_member(tagged):
    db, service, put = tagged
    album = put('scope-album', kind='album')
    japan = put('scope-japan', ['日本', 'censored'])
    taiwan = put('scope-taiwan', ['台灣', 'uncensored'])
    with db.write_transaction() as conn:
        conn.execute(text('INSERT INTO catalog_album_members VALUES(:a,:m)'),
                     [{'a': album, 'm': child} for child in (japan, taiwan)])
    inventory = InventoryService(db)
    values = {'type': 'album', 'attribute': ['country=日本', 'country=台灣', 'censorship=無碼'], 'country_mode': 'any'}
    assert inventory.overview(values)['total'] == 0  # No country common to every member.
    assert inventory.overview({**values, 'attribute_scope': 'members'})['total'] == 1
    assert inventory.overview({**values, 'attribute_scope': 'members', 'country_mode': 'all'})['total'] == 0
    assert inventory.overview({'type': 'album', 'attribute': ['country=日本', 'censorship=無碼'],
                               'country_mode': 'any', 'attribute_scope': 'members'})['total'] == 0
    service.update(japan, {'censorship': ['無碼']})
    assert inventory.overview({**values, 'attribute_scope': 'members', 'country_mode': 'all'})['total'] == 1


def test_country_all_members_matches_album_union_in_inventory_and_catalog(tagged):
    from src.flowinone.catalog.browse import CatalogService
    from src.flowinone.catalog.query import CatalogQuery
    from src.flowinone.catalog.query_params import query_pairs
    from src.flowinone.catalog.smart_collections import SmartCollectionService
    db, service, put = tagged
    albums = {key: put(key, kind='album') for key in ('split', 'malaysia-only', 'vietnam-only', 'both', 'empty')}
    malaysia = put('malaysia', ['馬來西亞'])
    vietnam = put('vietnam', ['越南'])
    both = put('both-countries', ['馬來西亞', '越南'])
    unknown = put('unknown-country')
    with db.write_transaction() as conn:
        conn.execute(text('INSERT INTO catalog_album_members VALUES(:a,:m)'), [
            {'a': albums[key], 'm': member}
            for key, members in [('split', [malaysia, vietnam, unknown]), ('malaysia-only', [malaysia]),
                                 ('vietnam-only', [vietnam]), ('both', [both])]
            for member in members
        ])
    # An album's own values cannot stand in for a matching member.
    service.update(albums['empty'], {'country': ['馬來西亞', '越南']})
    inventory, catalog = InventoryService(db), CatalogService(db)
    values = {'type': 'album', 'attribute': ['country=馬來西亞', 'country=越南'], 'attribute_scope': 'members'}

    def matched(options):
        inventory_ids = {item['id'] for item in inventory.overview(options)['items']}
        catalog_ids = {item['id'] for item in catalog.list(CatalogQuery.create(**options))['items']}
        assert catalog_ids == inventory_ids
        return inventory_ids

    assert matched({**values, 'country_mode': 'any'}) == {albums[key] for key in ('split', 'malaysia-only', 'vietnam-only', 'both')}
    assert matched({**values, 'country_mode': 'all'}) == {albums['split'], albums['both']}
    assert matched(values) == {albums['split'], albums['both']}  # Legacy URLs still require every country.
    assert matched({**values, 'attribute_scope': 'effective', 'country_mode': 'all'}) == {albums['both'], albums['empty']}
    keyword_query = CatalogQuery.create(
        q='country:馬來西亞 country:越南', type='album', attribute_scope='members', country_mode='any',
    )
    assert {item['id'] for item in catalog.list(keyword_query)['items']} == {albums['split'], albums['both']}
    assert ('attribute_scope', 'members') in query_pairs(keyword_query)
    smart = SmartCollectionService(db)
    keyword_collection = smart.save('成員國家搜尋', 'non-h', '', smart.from_query(keyword_query))
    assert smart.member_ids(keyword_collection, sources=['eagle'], eagle_allowed=True) == {albums['split'], albums['both']}
    saved = smart.save('成員國家聯集', 'non-h', '',
                       smart.from_query(CatalogQuery.create(**values, country_mode='all')))
    assert {item['id'] for item in catalog.list(CatalogQuery.create(target='collection:' + saved.key))['items']} == {albums['split'], albums['both']}
    with db.engine.connect() as conn:
        assert 'country' not in describe_many(conn, [albums['split']])[albums['split']]['common']
    # Manual clearing overrides the source country when computing the union.
    service.update(malaysia, {'country': []})
    assert matched({**values, 'country_mode': 'all'}) == {albums['both']}
    assert {item['id'] for item in catalog.list(CatalogQuery.create(target='collection:' + saved.key))['items']} == {albums['both']}


@pytest.mark.parametrize('excluded', ['deleted-member', 'stale-member', 'deleted-album', 'stale-album', 'nested'])
def test_country_member_union_uses_only_active_direct_members(tagged, excluded):
    db, _, put = tagged
    album = put('union-album', kind='album')
    malaysia = put('union-malaysia', ['馬來西亞'])
    vietnam = put('union-vietnam', ['越南'])
    nested = put('nested-album', kind='album')
    with db.write_transaction() as conn:
        conn.execute(text('INSERT INTO catalog_album_members VALUES(:a,:m)'),
                     [{'a': album, 'm': malaysia}, {'a': album, 'm': vietnam}])
        if excluded.startswith('deleted'):
            conn.execute(text('UPDATE catalog_items SET is_deleted=1 WHERE id=:id'),
                         {'id': vietnam if excluded.endswith('member') else album})
        elif excluded.startswith('stale'):
            conn.execute(text('UPDATE catalog_origins SET stale=1 WHERE catalog_item_id=:id'),
                         {'id': vietnam if excluded.endswith('member') else album})
        else:
            conn.execute(text('DELETE FROM catalog_album_members WHERE album_id=:a AND member_id=:m'),
                         {'a': album, 'm': vietnam})
            conn.execute(text('INSERT INTO catalog_album_members VALUES(:a,:m)'),
                         [{'a': album, 'm': nested}, {'a': nested, 'm': vietnam}])
    assert InventoryService(db).overview({'type': 'album', 'attribute': ['country=馬來西亞', 'country=越南'],
                                         'country_mode': 'all', 'attribute_scope': 'members'})['total'] == 0
