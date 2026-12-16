"""Evidence, scoped detail recommendations, and exclusions survive refresh."""
from alembic import command
from bs4 import BeautifulSoup
from sqlalchemy import text

from run import create_app
from src.flowinone.catalog.browse import CatalogService
from src.flowinone.catalog.query import CatalogQuery
from src.flowinone.catalog.sync import CatalogSyncService
from src.flowinone.catalog.topic_collections import TopicCollectionService
from src.flowinone.resource_library.database import _alembic_config, get_resource_database


def test_topic_collection_evidence_and_exclusion(tmp_path, monkeypatch):
    monkeypatch.setattr('src.flowinone.web.common.compute_feature_flags',
                        lambda: {'eagle': False, 'chrome': False, 'db': False})
    monkeypatch.setattr('src.flowinone.catalog.blueprint.is_eagle_available', lambda: True)
    path = tmp_path / 'topics.db'
    app = create_app({'TESTING': True, 'FLOWINONE_RESOURCE_DB_PATH': str(path),
                      'FLOWINONE_CATALOG_SYNC_INLINE': False})
    db = get_resource_database(path, migrate=True)
    sync = CatalogSyncService(db)

    def add(conn, key, title, kind, *, tag='', mode='nsfw', url=None):
        tags = [(mode, 'eagle')] + [(value, 'eagle') for value in tag.split()]
        return sync._upsert(conn, identity_key=key, source_key=key, source_kind='resources',
                            title=title, item_type=kind, tags=tags,
                            original_url=url or f'https://example.test/{key}',
                            detail_uri=f'https://example.test/{key}',
                            thumbnail_ref='/static/collection_nsfw.svg')

    with db.write_transaction() as conn:
        videos = [add(conn, f'video-{n}', title, 'video',
                      tag=('戶外', '户外')[n % 2] + (' 睡衣' if n < 2 else ''))
                  for n, title in enumerate(('山邊戶外散步睡衣', '週末户外活動睡衣', '小巷戶外訪談', '公園戶外速寫', '林間戶外觀察'))]
        for n, title in enumerate(('睡衣日常', '冬天睡衣穿搭', '旅館睡衣分享')):
            add(conn, f'sleepwear-{n}', title, 'video', tag='睡衣')
        false_hit = add(conn, 'shoot', '室內攝影', 'video', tag='戶外', url='https://example.test/shared')
        split = add(conn, 'shared', '戶外活動', 'video', url='https://example.test/shared')
        add(conn, 'wrong-mode', '郊區戶外參考', 'video', tag='戶外', mode='general')
        album = add(conn, 'album', '丘陵野外紀錄', 'album')
        pages = [add(conn, f'page-{n}', f'相片 {n}', 'image', tag='野外') for n in range(3)]
        conn.execute(text('INSERT INTO catalog_album_members VALUES(:album,:member)'),
                     [{'album': album, 'member': item} for item in pages])

    topics = TopicCollectionService(db)
    topics.refresh()
    key = 'topic-outdoors'
    assert set(row['id'] for row in topics.records(key)) == {*videos, album}
    service = CatalogService(db)
    query = CatalogQuery.create(mode='nsfw', target=f'collection:{key}', presentation='works')
    item_ids = [*videos, album, *pages, false_hit, split]
    assert service.matching_ids(query, item_ids) == {*videos, album}

    client = app.test_client()
    watch = BeautifulSoup(client.get(f'/watch/{videos[0]}/?mode=nsfw').data, 'html.parser')
    topics_block = watch.select_one('.topic-collections')
    assert [entry['data-topic-collection'] for entry in topics_block.select('[data-topic-collection]')] == [
        key, 'topic-sleepwear',
    ]
    assert watch.select_one('.media-reading-content #related')
    assert watch.select_one('.video-watch-layout + .topic-collections') is topics_block
    card = watch.select_one(f'[data-topic-collection="{key}"]')
    assert '5 部影片 · 1 本圖集' in card.get_text()
    assert card.img['src'] == '/static/collection_nsfw.svg'
    assert '作品標題' in card.get_text()
    result = client.get(card['href'])
    assert result.status_code == 200 and '整理作品' in result.get_data(as_text=True)
    album_response = client.get(f'/albums/{album}/?mode=nsfw')
    assert album_response.status_code == 200 and b'data-topic-collection="topic-outdoors"' in album_response.data
    image = client.get(f'/api/catalog/items/{pages[0]}?mode=nsfw').get_json()
    assert image['topic_collections'][0]['reason'] == '所屬圖集收錄於此集合'
    assert client.get(f'/api/catalog/items/{pages[0]}?mode=nsfw&source=bookmarks').status_code == 404

    manage = f'/library/collections/{key}/members/'
    csrf = BeautifulSoup(client.get(manage).data, 'html.parser').select_one('input[name=csrf_token]')['value']
    excluded = {'item_id': videos[0], 'action': 'exclude'}
    assert client.post(manage, data=excluded).status_code == 403
    assert client.post(manage, data={**excluded, 'csrf_token': csrf}).status_code == 303
    assert service.matching_ids(query, item_ids) == {*videos[1:], album}
    assert b'data-topic-collection="topic-outdoors"' not in client.get(f'/watch/{videos[0]}/?mode=nsfw').data

    with db.write_transaction() as conn:
        conn.execute(text("UPDATE catalog_items SET title='改為室內紀錄' WHERE id=:id"), {'id': videos[0]})
        service.mark_browse_data_changed(db, connection=conn)
    topics.refresh()
    record = next(row for row in topics.records(key) if row['id'] == videos[0])
    assert (record['matched'], record['excluded']) == (0, 1)

    with db.write_transaction() as conn:
        conn.execute(text("UPDATE catalog_items SET title='戶外自然觀察' WHERE id=:id"), {'id': videos[0]})
        service.mark_browse_data_changed(db, connection=conn)
    topics.refresh()
    assert service.matching_ids(query, item_ids) == {*videos[1:], album}
    assert client.post(manage, data={'item_id': videos[0], 'action': 'restore', 'csrf_token': csrf}).status_code == 303
    assert service.matching_ids(query, item_ids) == {*videos, album}

    # Reapplying the migration must rebuild memberships even without a Catalog change.
    config = _alembic_config(path)
    with db.engine.connect() as conn:
        revision = conn.exec_driver_sql(
            "SELECT metadata_json FROM runtime_state WHERE component='catalog_browse_cache'").scalar_one()
    command.downgrade(config, '0041_career_feedback')
    command.upgrade(config, '0042_topic_collections')
    with db.engine.connect() as conn:
        assert not conn.exec_driver_sql("SELECT 1 FROM runtime_state WHERE component='topic_collections_v1'").first()
        assert conn.exec_driver_sql("SELECT COUNT(*) FROM catalog_topic_collection_items").scalar_one() == 0
    # The current service needs the renamed modes. Keep the original cache revision
    # so later migrations cannot mask a stale topic refresh marker.
    command.upgrade(config, 'head')
    with db.engine.begin() as conn:
        conn.exec_driver_sql("UPDATE runtime_state SET metadata_json=? WHERE component='catalog_browse_cache'",
                             (revision,))
    topics.refresh()
    assert service.matching_ids(query, item_ids) == {*videos, album}
