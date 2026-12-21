from threading import Thread

import pytest
from bs4 import BeautifulSoup
from werkzeug.serving import make_server

from src.flowinone.catalog.browse import CatalogService
from src.flowinone.catalog.classification import ClassificationService
from src.flowinone.catalog.directories import directory
from src.flowinone.catalog.sync import CatalogSyncService
from test_video_channel import channel_library  # noqa: F401

pytestmark = pytest.mark.parametrize('channel_library', ['video'], indirect=True)
SCOPE = '?mode=general&source=eagle'


@pytest.fixture
def review_library(channel_library):
    app, db, ids, _, library, _ = channel_library
    sync = CatalogSyncService(db)
    with db.write_transaction() as c:
        c.exec_driver_sql("INSERT OR REPLACE INTO catalog_sync_state(source_kind,source_signature,status,synced_at) VALUES ('eagle',?,'ready','now')", (library,))
        for kind in ('video', 'album'):
            ids[kind] = sync._upsert(c, identity_key=kind, source_kind='eagle', source_key=kind,
                item_type=kind, title='Candidate '+kind, detail_uri='/EAGLE_video/example/',
                thumbnail_ref='/static/collection_general.svg', metadata={'folders':['watch']})
        for item in (ids['album'], ids['eagle-general-album']):
            c.exec_driver_sql("INSERT INTO catalog_album_face_profiles VALUES (?,?,'group','grouped',4,4,4,0)", (item, library))
        videos = sorted((ids['video'], ids['eagle-general-video']))
        for item in videos:
            c.exec_driver_sql("""UPDATE catalog_origins SET metadata_json=json_set(metadata_json,
                '$.source_fingerprint','rev') WHERE catalog_item_id=?""", (item,))
            c.exec_driver_sql("""INSERT INTO catalog_video_face_scans SELECT catalog_item_id,?,source_key,
                'rev','ready',12,3 FROM catalog_origins WHERE catalog_item_id=?""", (library,item))
        c.exec_driver_sql("""INSERT INTO catalog_video_face_matches VALUES (?,?,'strong','[[2,4,0.2],[7,9,0.3]]')""", tuple(videos))
    for kind in ('video','album'):
        ClassificationService(db).update(ids['eagle-general-'+kind], {'people':['Taylor']})
    ClassificationService(db).update(ids['album'], {'people':['Morgan']})
    row = next(r for r in directory(db, 'people', 'general', ('eagle',)).values() if r['label']=='Taylor')
    return app,db,ids,row['key']


def test_scoped_review(review_library):
    app,db,ids,key = review_library
    client = app.test_client()
    url = '/directory/'+key+'/suggestions/'+SCOPE
    assert client.get(url.replace('eagle','local')).status_code == 404
    assert client.get(url.replace('general&','nsfw&')).status_code == 404
    html = BeautifulSoup(client.get(url+'&credits=solo').data, 'html.parser')
    assert len(html.select('.review-grid article')) == 1
    assert len(html.select('.review-grid a[href*="t="]')) >= 2
    data = {i['name']:i['value'] for i in html.select('form input[name]') if i['name'] in ('csrf_token','selection')}
    data['action'] = 'accepted'
    CatalogService(db).record_event(ids['video'], 'hide')
    assert client.post(url, data=data).status_code == 409
    CatalogService(db).record_event(ids['video'], 'unhide')
    with db.write_transaction() as c:
        c.exec_driver_sql("UPDATE catalog_video_face_scans SET source_revision='expired'")
        CatalogService.mark_browse_data_changed(db, connection=c)
    assert client.post(url, data=data).status_code == 409
    with db.engine.connect() as c:
        assert not c.exec_driver_sql('SELECT 1 FROM item_people').first()


@pytest.mark.parametrize('width', [1280,1440])
def test_person_suggestions_desktop(review_library, width):
    from playwright.sync_api import sync_playwright, expect
    app,db,ids,key = review_library
    server = make_server('127.0.0.1',0,app,threaded=True)
    thread = Thread(target=server.serve_forever,daemon=True)
    thread.start()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel='chrome')
            page = browser.new_page(viewport=dict(width=width,height=900))
            page.set_default_timeout(5000)
            base = f'http://127.0.0.1:{server.server_port}'
            page.goto(base+'/directory/people/'+SCOPE)
            page.locator('.directory-grid a',has_text='Taylor').click()
            page.get_by_text('待確認 2',exact=True).click()
            check = page.locator('.review-grid input')
            expect(check).to_have_count(2)
            assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
            check.first.check()
            page.get_by_text('不是本人',exact=True).click()
            page.get_by_text('已排除 1',exact=True).click()
            check.first.check()
            page.get_by_text('恢復待確認',exact=True).click()
            page.get_by_text('待確認 2',exact=True).click()
            expect(check).to_have_count(2)
            for box in check.all():
                box.check()
            page.get_by_text('確認加入',exact=True).click()
            page.get_by_text('已加入 2',exact=True).click()
            with db.engine.connect() as c:
                assert c.exec_driver_sql('SELECT count(*) FROM people').scalar()==1
                assert {r[0] for r in c.exec_driver_sql('SELECT catalog_item_id FROM item_people')}=={ids['album'],ids['video']}
            page.get_by_text('← 返回人物集合').click()
            expect(page.locator('.directory-profile')).to_contain_text('4 作品')
            assert key in page.url
            page.get_by_text('待確認 0',exact=True).click()
            page.get_by_text('已加入 2',exact=True).click()
            check.first.check()
            page.get_by_text('撤銷加入',exact=True).click()
            expect(page.get_by_text('待確認 1',exact=True)).to_be_visible()
            browser.close()
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
