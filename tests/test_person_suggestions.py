import re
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


def seed_faces(db, ids):
    from io import BytesIO
    from PIL import Image
    from src.flowinone.catalog.face_index import MODEL
    from src.flowinone.catalog.video_face_candidates import SOURCE_REVISION

    np = pytest.importorskip('numpy')
    with db.write_transaction() as c:
        c.exec_driver_sql('DELETE FROM catalog_video_face_matches')
        c.exec_driver_sql('DELETE FROM catalog_album_face_profiles')
        for n, (name, seconds, single) in enumerate([
            ('eagle-general-video', 8, False), ('eagle-general-image', None, True),
            ('video', 18, True), ('eagle-general-video', 24, False),
        ]):
            item = ids[name]
            c.exec_driver_sql(f"""INSERT OR IGNORE INTO face_scan_inputs SELECT i.id,?,o.source_key,
                {SOURCE_REVISION},?,3 FROM catalog_items i JOIN catalog_origins o ON o.catalog_item_id=i.id
                WHERE i.id=?""", ('a'*64, MODEL, item))
            jpeg = BytesIO()
            Image.new('RGB',(224,224),(n*40,80,120)).save(jpeg,'JPEG')
            vector = np.zeros(512,dtype='<f4')
            vector[0] = 1
            c.exec_driver_sql('INSERT INTO face_observations VALUES(?,?,?,?,?,?,?,?)',
                (f'face-{n}',item,vector.tobytes(),10-n,single,seconds,'[]',jpeg.getvalue()))
        CatalogService.mark_browse_data_changed(db, connection=c)


def test_face_index_scope_and_automatic_seeds(review_library):
    app,db,ids,key = review_library
    seed_faces(db, ids)
    def current():
        return directory(db,'people','general',('eagle',))[key]
    assert current()['pending']==0
    with db.write_transaction() as c:
        c.exec_driver_sql("UPDATE face_observations SET single_subject=1")
        c.exec_driver_sql("INSERT INTO catalog_album_members VALUES (?,?)",(ids['album'], ids['eagle-general-image']))
        CatalogService.mark_browse_data_changed(db, connection=c)
    assert current()['auto_reference']
    assert set(current()['suggestions'])=={ids['album'],ids['video']}
    html = BeautifulSoup(app.test_client().get('/directory/'+key+'/suggestions/'+SCOPE).data,'html.parser')
    assert len(html.select('.face-pair img'))==4
    assert html.find('a',string='查看配對照片 ↗')['href'].startswith(f'/view/{ids["eagle-general-image"]}/?')
    assert 't=18' in html.find('a',string='00:18.000')['href']
    CatalogService(db).record_event(ids['eagle-general-image'],'hide')
    assert set(current()['suggestions'])=={ids['video']}
    with db.write_transaction() as c:
        c.exec_driver_sql("UPDATE face_scan_inputs SET source_revision='outdated' WHERE item_id=?",(ids['video'],))
        CatalogService.mark_browse_data_changed(db, connection=c)
    assert current()['pending']==0


@pytest.mark.parametrize('width',[1280,1440])
def test_person_references_desktop(review_library,width):
    from playwright.sync_api import sync_playwright, expect
    app,db,ids,key = review_library
    seed_faces(db, ids)
    server = make_server('127.0.0.1',0,app,threaded=True)
    thread = Thread(target=server.serve_forever,daemon=True)
    thread.start()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel='chrome')
            page = browser.new_page(viewport=dict(width=width,height=900))
            page.set_default_timeout(6000)
            base = f'http://127.0.0.1:{server.server_port}'
            page.goto(base+'/collections/'+key+'/'+SCOPE)
            page.get_by_text('選擇封面',exact=True).click()
            refs = page.locator('#references')
            refs.get_by_label('同時設為封面').first.check()
            refs.get_by_text('設為比對參考',exact=True).first.click()
            expect(refs.get_by_text('移除參考臉')).to_have_count(1)
            refs.get_by_text('設為比對參考',exact=True).first.click()
            expect(refs.get_by_text('移除參考臉')).to_have_count(2)
            refs.get_by_text('查看推薦作品').click()
            expect(page.locator('.face-pair')).to_have_count(2)
            expect(page.locator('.directory-profile img')).to_have_attribute('src',re.compile('^data:image/jpeg'))
            assert page.locator('.face-pair img').evaluate_all('async imgs=>{await Promise.all(imgs.map(i=>i.decode()));return imgs.every(i=>i.naturalWidth===224)}')
            assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
            page.get_by_text('管理參考臉',exact=True).click()
            refs.get_by_text('移除參考臉').first.click()
            expect(refs.get_by_text('移除參考臉')).to_have_count(1)
            refs.get_by_text('移除參考臉').first.click()
            expect(refs.get_by_text('移除參考臉')).to_have_count(0)
            refs.get_by_text('查看推薦作品').click()
            expect(page.get_by_text('待確認 0',exact=True)).to_be_visible()
            with db.engine.connect() as c:
                assert not c.exec_driver_sql('SELECT 1 FROM item_people').first()
            browser.close()
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def test_face_index_incremental_and_pinned_frames(review_library, tmp_path, monkeypatch):
    from types import SimpleNamespace
    from src.flowinone.catalog import album_face_model, face_index, video_face_scan
    from src.flowinone.catalog.face_matching import set_reference

    np = pytest.importorskip('numpy')
    cv = pytest.importorskip('cv2')
    app,db,ids,key = review_library
    item = ids['eagle-general-video']
    face = np.array([60,60,110,110,90,95,130,95,0,0,0,0,0,0,.95])
    model = SimpleNamespace(cv=cv,np=np,detect=lambda frame:[face],encode=lambda *_:np.ones(512))
    monkeypatch.setattr(album_face_model,'BuffaloFaceModels',lambda *a,**k:model)
    monkeypatch.setattr(video_face_scan,'indexed_root',lambda *_:('a'*64,tmp_path))
    monkeypatch.setattr(face_index,'inputs',lambda *_:{item})
    monkeypatch.setattr(face_index,'timed_frames',lambda *a,samples: [
        (n+.5,np.zeros((250,250,3),np.uint8)) for n in range(samples)])
    args = db,'general',tmp_path,1,'ffmpeg',lambda *_:None
    assert face_index.refresh(*args)==dict(checked=1,observations=3,errors=0)
    assert face_index.refresh(*args)['checked']==0
    with db.engine.connect() as c:
        ident = c.exec_driver_sql('SELECT id FROM face_observations WHERE seconds=2.5').scalar_one()
        cover, cluster = c.exec_driver_sql("""SELECT f.id,m.cluster FROM face_observations f
            JOIN face_members m ON m.face=f.id WHERE f.seconds=1.5 AND m.mode='general'""").one()
    client = app.test_client()
    detail = '/faces/'+cluster+'/'+SCOPE+'&tab=manage'
    token = BeautifulSoup(client.get(detail).data,'html.parser').select_one('[name=csrf_token]')['value']
    assert client.post(detail,data=dict(csrf_token=token,action='cover',face=cover)).status_code==303
    row = directory(db,'people','general',('eagle',))[key]
    set_reference(db,row,ident,False,False,CatalogService(db).catalog_revision())
    assert face_index.refresh(*args,frames=1,force=True)['checked']==1
    with db.engine.connect() as c:
        assert c.exec_driver_sql('SELECT cover FROM face_clusters WHERE id=?',(cluster,)).scalar_one()==cover
    assert directory(db,'people','general',('eagle',))[key]['reference_count']==1
    with db.write_transaction() as c:
        c.exec_driver_sql("""UPDATE catalog_origins SET metadata_json=json_set(metadata_json,
            '$.source_fingerprint','rev2') WHERE catalog_item_id=?""",(item,))
    assert face_index.refresh(*args)['checked']==1
    assert client.get(detail).status_code==404
    with db.write_transaction() as c:
        c.exec_driver_sql("UPDATE catalog_origins SET metadata_json=json_set(metadata_json,'$.ext','url') WHERE catalog_item_id=?",(item,))
    assert face_index.refresh(*args,force=True)['checked']==0
    with db.engine.connect() as c:
        assert not c.exec_driver_sql('SELECT 1 FROM person_face_references').first()
        history=c.exec_driver_sql("""SELECT metadata_json FROM runtime_state
            WHERE component LIKE 'retired-face-input:%'""").scalar_one()
        assert ident in history and cover in history and key in history
        assert not c.exec_driver_sql('PRAGMA foreign_key_check').all()


def test_offline_gif_decode(tmp_path,monkeypatch,review_library):
    from types import SimpleNamespace
    from PIL import Image
    from src.flowinone.catalog.person_portraits import timed_frames
    cv = pytest.importorskip('cv2')
    monkeypatch.setattr(cv,'imdecode',lambda *_:None)
    folder = tmp_path / 'ABC.info'
    folder.mkdir()
    Image.new('RGB',(120,80),'blue').save(folder/'test.gif')
    row = SimpleNamespace(source_key='ABC',item_type='image',ext='gif')
    seconds, frame = next(timed_frames(tmp_path,row,'ffmpeg'))
    assert seconds is None and frame.shape==(80,120,3)
    assert frame[0,0].tolist()==[255,0,0]


def test_index_refuses_inactive_library(review_library, monkeypatch):
    from src.flowinone.catalog.eagle_library import EagleLibraryService
    from src.flowinone.catalog.face_index import inputs
    _, db, _, _ = review_library
    monkeypatch.setattr(EagleLibraryService, 'status', lambda self: {'allowed': False})
    with pytest.raises(ValueError, match='主要資源庫'):
        inputs(db, 'general', 4)


def seed_explore(db, ids):
    seed_faces(db, ids)
    import numpy as np
    with db.write_transaction() as c:
        for face, angle in [('face-1', 1.2), ('face-2', 1.3), ('face-3', 2.7)]:
            vector = np.zeros(512, dtype='<f4')
            vector[:2] = np.cos(angle), np.sin(angle)
            c.exec_driver_sql('UPDATE face_observations SET embedding=? WHERE id=?', (vector.tobytes(), face))


def test_explore_scope_and_reference(review_library):
    from src.flowinone.catalog.face_matching import set_reference
    app, db, ids, key = review_library
    seed_explore(db, ids)
    client = app.test_client()
    url = '/api/catalog/items/' + ids['video'] + '/explore' + SCOPE + '&kind=faces'
    assert client.get(url.replace('general', 'nsfw')).status_code == 404
    assert client.get(url.replace('eagle', 'local')).status_code == 404
    assert client.get(url + '&selected=face-1').status_code == 404
    result = client.get(url).get_json()
    assert result['selected'] == 'face-2'
    assert [i['id'] for i in result['items']] == [ids['eagle-general-video']]
    row = directory(db, 'people', 'general', ('eagle',))[key]
    set_reference(db, row, 'face-0', False, False, CatalogService(db).catalog_revision())
    assert client.get(url).json['groups'][0]['label'] == 'Taylor'
    assert len(client.get(url + '&include=1').json['items']) == 2
    with db.write_transaction() as c:
        c.exec_driver_sql("UPDATE face_scan_inputs SET source_revision='old' WHERE item_id=?", (ids['video'],))
    assert not client.get(url).json['choices']


@pytest.mark.parametrize('width', [1280, 1440])
def test_face_explore_desktop(review_library, width):
    from playwright.sync_api import sync_playwright, expect
    app, db, ids, key = review_library
    seed_explore(db, ids)
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel='chrome')
            page = browser.new_page(viewport=dict(width=width, height=900))
            page.set_default_timeout(5000)
            page.goto(f'http://127.0.0.1:{server.server_port}/navigator/{SCOPE}&channel=video')
            card = page.locator(f'[data-navigator-item="{ids["eagle-general-video"]}"]').first
            card.hover()
            card.locator('.gallery-card-more summary').click()
            card.get_by_text('找相似長相').click()
            dialog = page.locator('.explore-dialog')
            expect(dialog.locator('.explore-strip button')).to_have_count(2)
            dialog.get_by_role('button', name='人臉 1').click()
            expect(dialog.get_by_role('button', name='相似人物')).to_have_attribute('aria-pressed', 'true')
            expect(dialog.locator('.explore-grid button')).to_have_count(1)
            dialog.get_by_text('未確認人物', exact=True).click()
            expect(dialog.locator('.explore-grid a')).to_have_count(2)
            dialog.get_by_text('← 返回').click()
            dialog.get_by_text('相關作品').click()
            expect(dialog.locator('.explore-grid a')).to_have_count(2)
            page.keyboard.press('Escape')
            expect(dialog).to_have_count(0)
            browser.close()
    finally:
        server.shutdown()
        thread.join()


def test_face_library_persistence_scope_and_auto(review_library, monkeypatch):
    from src.flowinone.catalog import face_index, face_jobs
    from src.flowinone.resource_library.jobs import JobQueue
    app, db, ids, key = review_library
    seed_faces(db, ids)
    client = app.test_client()
    base = '/faces/' + SCOPE
    html = BeautifulSoup(client.get(base).data, 'html.parser')
    card = html.select_one('.face-people a')
    assert '2 影片 · 1 圖片' in card.text
    url = card['href']
    assert client.get(url.replace('eagle','local')).status_code == 404
    assert client.get(url.replace('general','nsfw')).status_code == 404
    token = html.select_one('input[name=csrf_token]')['value']

    def post(action, **values):
        return client.post(url, data=dict(csrf_token=token, action=action, **values))

    assert post('identity', target='invalid').status_code == 400
    assert post('identity', target=key, label='Example').status_code == 303
    assert post('exclude', face='face-1').status_code == 303
    assert post('cover', face='face-1').status_code == 400
    with db.write_transaction() as c:
        c.exec_driver_sql("""INSERT INTO face_observations SELECT 'new',item_id,embedding,quality,
            single_subject,36,bbox,jpeg FROM face_observations WHERE id='face-2'""")
    result = client.get(url).get_data(as_text=True)
    assert '00:36.000' in result and 'Example' in result and 'Taylor' in result
    assert '圖片 0' in result
    assert post('restore',face='face-1').status_code == 303
    assert '圖片 1' in client.get(url).get_data(as_text=True)
    with db.engine.connect() as c:
        assert not c.exec_driver_sql('SELECT 1 FROM item_people').first()
        assert c.exec_driver_sql('SELECT COUNT(*) FROM face_clusters').scalar()==1
    CatalogService(db).record_event(ids['video'],'hide')
    assert '00:36.000' not in client.get(url).get_data(as_text=True)
    assert post('split',face='face-2').status_code == 400
    with db.write_transaction() as c:
        c.exec_driver_sql("UPDATE face_scan_inputs SET source_revision='old'")
    assert client.get(url).status_code == 404
    auto = '/faces/auto/'+SCOPE
    assert client.post(auto,data=dict(csrf_token=token,enable='1')).status_code==303
    job, = JobQueue(db).list_active('catalog_face_index')
    calls = []
    monkeypatch.setattr(face_index,'refresh',lambda *args,**kw: calls.append(kw) or dict(errors=0))
    monkeypatch.setattr(face_jobs.shutil,'which',lambda _: 'ffmpeg')
    face_jobs.run(db, **job['payload'])
    assert calls == [dict(photos=None,expected_library='a'*64)]
    assert client.post(auto,data=dict(csrf_token=token,enable='0')).status_code==303
    face_jobs.run(db, **job['payload'])
    assert len(calls)==1


@pytest.mark.parametrize('width',[1280,1440])
def test_face_library_desktop(review_library,width,tmp_path):
    from playwright.sync_api import sync_playwright, expect
    app, db, ids, key = review_library
    seed_faces(db, ids)
    with db.write_transaction() as c:
        c.exec_driver_sql("INSERT INTO catalog_album_members VALUES (?,?)",(ids['album'],ids['eagle-general-image']))
        CatalogService.mark_browse_data_changed(db,connection=c)
    server = make_server('127.0.0.1',0,app,threaded=True)
    thread = Thread(target=server.serve_forever,daemon=True)
    thread.start()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel='chrome')
            page = browser.new_page(viewport=dict(width=width,height=900))
            page.set_default_timeout(5000)
            page.goto(f'http://127.0.0.1:{server.server_port}/directory/people/{SCOPE}')
            page.get_by_text('人臉探索',exact=True).click()
            expect(page.locator('.face-people article')).to_have_count(1)
            page.screenshot(path=tmp_path/f'overview-{width}.png')
            from urllib.parse import urlsplit
            group_path = urlsplit(page.locator('.face-people a').get_attribute('href')).path
            page.goto(f'http://127.0.0.1:{server.server_port}/watch/{ids["eagle-general-video"]}/{SCOPE}')
            expect(page.locator('.work-faces [data-video-face-seek]')).to_have_count(2)
            page.locator('[data-work-face]').click()
            assert urlsplit(page.url).path == group_path
            for work in (ids['album'], ids['eagle-general-image'], ids['video']):
                page.goto(f'http://127.0.0.1:{server.server_port}/faces/{SCOPE}&work={work}&minimum=1')
                expect(page.locator('[data-work-scope]')).to_be_visible()
                assert urlsplit(page.locator('.face-people a').get_attribute('href')).path == group_path
            page.locator('.face-people a').click()
            expect(page.locator('.review-grid article')).to_have_count(3)
            expect(page.get_by_text('00:18.000')).to_have_attribute('href', re.compile(r't=18'))
            page.get_by_text('圖集 1',exact=True).click()
            expect(page.locator('.review-grid article')).to_have_count(1)
            expect(page.locator('.review-grid a').first).to_have_attribute('href',re.compile(ids['eagle-general-image']))
            page.get_by_text('管理人臉',exact=True).click()
            page.get_by_text('鎖定群組',exact=True).click()
            expect(page.get_by_text('已鎖定，新增人臉不會自動加入。')).to_be_visible()
            page.get_by_text('解除群組鎖定',exact=True).click()
            page.get_by_label('關聯人物').select_option(key)
            page.get_by_text('儲存人物',exact=True).click()
            expect(page.locator('h1')).to_have_text('Taylor')
            page.screenshot(path=tmp_path/f'manage-{width}.png')
            assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
            page.locator('[value="face-2"]').check()
            page.get_by_text('設為封面',exact=True).click()
            expect(page.locator('.face-choices label',has_text='目前封面').locator('input')).to_have_value('face-2')
            page.locator('[value="face-1"]').check()
            page.get_by_text('拆成新群組',exact=True).click()
            expect(page.locator('.face-choices input')).to_have_count(1)
            page.get_by_text('← 人臉探索').click()
            expect(page.locator('.face-people article')).to_have_count(1)
            page.get_by_label('作品數',exact=True).select_option('1')
            page.locator('.face-filters button').click()
            expect(page.locator('.face-people article')).to_have_count(2)
            page.get_by_text('Taylor',exact=True).click()
            page.get_by_text('管理人臉',exact=True).click()
            page.get_by_text('合併其他群組').click()
            page.get_by_label('要合併的群組').select_option(index=1)
            page.locator('.face-merge input[type=checkbox]').check()
            page.get_by_text('確認合併').click()
            expect(page.locator('.face-choices input')).to_have_count(4)
            browser.close()
    finally:
        server.shutdown()
        thread.join()


def test_face_library_all_batches_and_excluded_only(review_library):
    import numpy as np
    from src.flowinone.catalog.face_clusters import grouped

    app, db, ids, _ = review_library
    seed_faces(db, ids)
    # More than the similarity dialog's 512 observations and 36 groups.
    with db.write_transaction() as conn:
        vectors = np.eye(50, 512, dtype='<f4')
        conn.exec_driver_sql("""INSERT INTO face_observations
            SELECT ?,item_id,?,quality,single_subject,seconds,bbox,jpeg FROM face_observations WHERE id='face-2'""",
            [(f'extra-{i}',vectors[1+i%49].tobytes()) for i in range(520)])
    rows = grouped(db,'general')
    assert len(rows)==524 and len({r.cluster for r in rows})==50
    assert len({r.cluster for r in rows if r.id in ('extra-0','extra-490')})==1
    client = app.test_client()
    url = '/faces/'+SCOPE
    html = BeautifulSoup(client.get(url+'&minimum=1&page=2&tab=video').data,'html.parser')
    assert len(html.select('.face-people article'))==2
    token = html.select_one('[name=csrf_token]')['value']
    key = next(r.cluster for r in rows if r.id=='face-1')
    detail = '/faces/'+key+'/'+SCOPE
    selected = [r.id for r in rows if r.cluster==key]
    assert client.post(detail,data=dict(action='exclude',face=selected,csrf_token=token)).status_code==303
    assert '未命名人物 '+key[:6].upper() not in client.get(url+'&tab=image').get_data(as_text=True)
    html = BeautifulSoup(client.get(url+'&state=excluded').data,'html.parser')
    assert key in html.select_one('.face-people a')['href']
    assert client.post(detail,data=dict(action='restore',face='face-1',csrf_token=token)).status_code==303
    assert '圖片 1' in client.get(detail).get_data(as_text=True)


def seed_disagreement(db, ids):
    import numpy as np
    seed_faces(db, ids)
    # Both match the quality anchor at .8, but match each other at .28.
    with db.write_transaction() as conn:
        for face, delta in [('face-1', .6), ('face-2', -.6)]:
            vector = np.zeros(512, dtype='<f4')
            vector[:2] = .8, delta
            conn.exec_driver_sql('UPDATE face_observations SET embedding=? WHERE id=?',
                                 (vector.tobytes(), face))


def test_face_review_stale_and_filtered(review_library):
    app, db, ids, _ = review_library
    seed_disagreement(db, ids)
    client = app.test_client()
    base = '/faces/'+SCOPE

    def links(query):
        return BeautifulSoup(client.get(base+query).data,'html.parser').select('.face-people a')

    assert not links('&minimum=5')
    assert not links('&media=albums')
    card, = links('&media=mixed&review=pending')
    url = card['href']
    html = BeautifulSoup(client.get(url).data, 'html.parser')
    assert '3 對人臉中有 1 對' in html.get_text()
    payload = {i['name']:i['value'] for i in html.select('.face-audit input')}
    assert client.post(url.replace('source=eagle','source=local'),data=dict(payload,action='reviewed')).status_code==404
    assert client.post(url,data=dict(payload,action='reviewed')).status_code==303
    assert not links('&review=pending')
    assert links('&review=reviewed&state=unknown')
    with db.write_transaction() as conn:
        conn.exec_driver_sql("""INSERT INTO face_observations SELECT 'additional',item_id,embedding,
            quality,single_subject,48,bbox,jpeg FROM face_observations WHERE id='face-3'""")
    assert links('&review=pending')
    assert client.post(url,data=dict(payload,action='reviewed')).status_code==409
    assert not links('&review=reviewed')
    with db.write_transaction() as conn:
        for item in (ids['album'], ids['eagle-general-album']):
            conn.exec_driver_sql("INSERT INTO catalog_album_members VALUES (?,?)",(item,ids['eagle-general-image']))
        CatalogService.mark_browse_data_changed(db,connection=conn)
    assert links('&media=albums')
    assert links('&media=mixed')
    CatalogService(db).record_event(ids['album'],'hide')
    assert not links('&media=albums')


def test_retry_only_videos_without_faces(review_library, tmp_path, monkeypatch):
    from src.flowinone.catalog import album_face_model, face_index, video_face_scan
    from types import SimpleNamespace

    app, db, ids, _ = review_library
    seed_faces(db, ids)
    target = ids['video']
    with db.write_transaction() as conn:
        conn.exec_driver_sql('DELETE FROM face_observations WHERE item_id=?', (target,))
    seen = []
    monkeypatch.setattr(face_index, 'inputs', lambda *_: set(ids.values()))
    monkeypatch.setattr(video_face_scan,'indexed_root',lambda *_:('a'*64,tmp_path))
    monkeypatch.setattr(album_face_model,'BuffaloFaceModels',lambda *a,**kw: SimpleNamespace())
    monkeypatch.setattr(face_index,'timed_frames',lambda root,row,ffmpeg,samples: seen.append((row.id,samples)))
    monkeypatch.setattr(face_index,'observe',lambda *_: [])
    args = db,'general',tmp_path,1,'ffmpeg',lambda *_:None
    assert face_index.refresh(*args,frames=24,retry_missing_videos=True)['checked']==1
    assert seen==[(target,24)]
    assert face_index.refresh(*args,frames=24,retry_missing_videos=True)['checked']==0
    with db.engine.connect() as conn:
        assert conn.exec_driver_sql('SELECT COUNT(*) FROM face_observations').scalar()==3
        assert conn.exec_driver_sql('SELECT samples FROM face_scan_inputs WHERE item_id=?',(target,)).scalar()==24


@pytest.mark.parametrize('width',[1280,1440])
def test_face_review_desktop(review_library,width,tmp_path):
    from playwright.sync_api import sync_playwright, expect
    app, db, ids, _ = review_library
    seed_disagreement(db, ids)
    server = make_server('127.0.0.1',0,app,threaded=True)
    thread = Thread(target=server.serve_forever,daemon=True)
    thread.start()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel='chrome')
            page = browser.new_page(viewport=dict(width=width,height=900))
            page.set_default_timeout(8000)
            page.goto(f'http://127.0.0.1:{server.server_port}/faces/{SCOPE}')
            expect(page.locator('[name=minimum]')).to_have_value('2')
            page.get_by_text('待複核 1',exact=True).click()
            page.locator('[name=media]').select_option('mixed')
            page.get_by_role('searchbox', name='搜尋人物').press('Enter')
            expect(page.locator('.face-people article')).to_have_count(1)
            assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
            page.screenshot(path=tmp_path/f'filters-{width}.png')
            page.locator('.face-people a').click()
            expect(page.locator('.face-audit')).to_contain_text('33.3%')
            expect(page.locator('.face-choices input').first).to_have_value('face-1')
            page.screenshot(path=tmp_path/f'review-{width}.png')
            assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
            page.get_by_text('標記整群已複核',exact=True).click()
            expect(page.locator('.face-audit strong')).to_have_text('已複核')
            page.get_by_text('← 人臉探索').click()
            expect(page.locator('[name=media]')).to_have_value('mixed')
            expect(page.locator('.face-people article')).to_have_count(0)
            page.locator('[name=review]').select_option('reviewed')
            page.locator('.face-filters button').click()
            page.locator('.face-people a').click()
            page.get_by_text('重新複核',exact=True).click()
            expect(page.locator('.face-audit strong')).to_have_text('待複核')
            page.locator('[value=face-1]').check()
            page.get_by_text('排除所選',exact=True).click()
            expect(page.locator('.face-choices input')).to_have_count(3)
            expect(page.get_by_text('已排除 1',exact=True)).to_be_visible()
            browser.close()
    finally:
        server.shutdown()
        thread.join()


def test_credit_and_tag_clues_are_separate(review_library):
    app, db, ids, key = review_library
    seed_faces(db, ids)
    with db.write_transaction() as conn:
        conn.exec_driver_sql("INSERT INTO catalog_tags VALUES('hint','Taylor','taylor','now')")
        conn.exec_driver_sql("INSERT INTO catalog_item_tags VALUES(?,'hint','eagle',1,'now')",
                             (ids['video'],))
    client = app.test_client()
    page = BeautifulSoup(client.get('/faces/'+SCOPE+'&state=clues&q=taylor').data, 'html.parser')
    link = page.select_one('.face-people a')
    assert '署名 1 件 · 同名標籤 1 件' in link.text
    token = page.select_one('input[name=csrf_token]')['value']
    assert client.post(link['href'],data=dict(csrf_token=token,action='identity',target=key)).status_code == 303
    with db.engine.connect() as conn:
        assert conn.exec_driver_sql("SELECT COUNT(*) FROM people").scalar() == 1
        assert conn.exec_driver_sql("SELECT COUNT(*) FROM item_people").scalar() == 0
    assert key in directory(db,'people','general',('eagle',))


@pytest.mark.parametrize('width',[1280,1440])
def test_identity_confirmation_desktop(review_library, width):
    from playwright.sync_api import sync_playwright, expect
    app, db, ids, key = review_library
    seed_faces(db, ids)
    ClassificationService(db).update(ids['eagle-general-image'], {'people':['Taylor']})
    client = app.test_client()
    client.get('/faces/'+SCOPE)
    url = '/directory/'+key+'/identities/'+SCOPE
    card = BeautifulSoup(client.get(url).data, 'html.parser').select_one('[data-identity]')
    values = {i['name']:i['value'] for i in card.select('input[type=hidden]')}
    assert client.post(url,data=dict(values,action='confirm',face='face-2')).status_code==400
    assert client.post(url,data=dict(values,action='later')).status_code==303
    assert client.post(url,data=dict(values,action='confirm',face='face-0')).status_code==409
    assert client.post(url+'&status=later',data=dict(values,action='pending')).status_code==303
    server = make_server('127.0.0.1',0,app,threaded=True)
    thread = Thread(target=server.serve_forever,daemon=True)
    thread.start()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel='chrome')
            page = browser.new_page(viewport=dict(width=width,height=900))
            page.goto(f'http://127.0.0.1:{server.server_port}/directory/people/{SCOPE}')
            page.get_by_label('缺少參考臉').check()
            page.get_by_label('跨作品待確認').check()
            page.get_by_role('search',name='篩選目錄').get_by_role('button',name='搜尋').click()
            expect(page.locator('.directory-grid article')).to_have_count(1)
            page.get_by_text('確認人臉',exact=True).click()
            expect(page.locator('[data-identity]')).to_contain_text('署名 2 / 3 件')
            expect(page.locator('[data-identity] img')).to_have_count(2)
            page.get_by_text('不是本人', exact=True).click()
            page.get_by_text('已排除 1').click()
            page.get_by_text('恢復待確認').click()
            page.get_by_text('待確認 1').click()
            page.get_by_label('人臉 2').check()
            page.get_by_text('確認為本人並設為封面及參考臉').click()
            expect(page.get_by_text('已關聯 1')).to_have_attribute('aria-current','page')
            assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
            browser.close()
    finally:
        server.shutdown()
        thread.join()
    with db.engine.connect() as conn:
        assert conn.exec_driver_sql('SELECT target,cover FROM face_clusters').one()==(key,'face-1')
        assert conn.exec_driver_sql('SELECT face_id FROM person_face_references').scalar()=='face-1'
        assert conn.exec_driver_sql("SELECT COUNT(*) FROM catalog_artifacts WHERE artifact_type='person_pick'").scalar()==1
        assert not conn.exec_driver_sql('SELECT 1 FROM item_people').first()
    assert directory(db,'people','general',('eagle',))[key]['reference_source']=='pinned'


def test_shared_edits_reach_recommendations_and_similarity(review_library):
    app,db,ids,key = review_library
    seed_faces(db,ids)
    client = app.test_client()
    page = BeautifulSoup(client.get('/faces/'+SCOPE).data,'html.parser')
    url = page.select_one('.face-people a')['href']
    csrf = page.select_one('input[name=csrf_token]')['value']
    def edit(action,**kwargs):
        assert client.post(url,data=dict(csrf_token=csrf,action=action,**kwargs)).status_code==303
    def offers():
        return directory(db,'people','general',('eagle',))[key]['suggestions']
    explore = '/api/catalog/items/'+ids['video']+'/explore'+SCOPE+'&kind=faces&include=1'
    edit('identity',target=key)
    assert offers()[ids['video']]['evidence']['kind']=='cluster'
    assert client.get(explore).json['groups'][0]['label']=='Taylor'
    assert '已關聯人臉群組' in client.get('/directory/'+key+'/suggestions/'+SCOPE).get_data(as_text=True)
    edit('exclude',face='face-2')
    assert not client.get(explore).json['choices']
    assert ids['video'] not in offers()
    edit('restore',face='face-2')
    assert ids['video'] in offers()
    edit('split',face='face-2')
    assert ids['video'] not in offers()
    assert client.get(explore.replace('&include=1','')).json['items']
    with db.engine.connect() as conn:
        assert not conn.exec_driver_sql('SELECT 1 FROM item_people').first()


def test_coverage_and_legacy_corrections(review_library,monkeypatch):
    from src.flowinone.catalog.face_coverage import coverage
    from src.flowinone.catalog import person_portraits
    app,db,ids,key = review_library
    with db.engine.connect() as conn:
        old = conn.exec_driver_sql("SELECT * FROM catalog_video_face_matches").one()
    seed_faces(db,ids)
    with db.write_transaction() as conn:
        conn.exec_driver_sql("INSERT INTO catalog_video_face_matches VALUES (?,?,?,?)",tuple(old))
    client = app.test_client()
    page = BeautifulSoup(client.get('/faces/'+SCOPE).data,'html.parser')
    assert coverage(db,'general')['video']==dict(legacy=1,shared=1,overlap=1,legacy_only=0,shared_only=0)
    assert ids['video'] in directory(db,'people','general',('eagle',))[key]['suggestions']
    token = page.select_one('input[name=csrf_token]')['value']
    assert client.post(page.select_one('.face-people a')['href'],
        data=dict(csrf_token=token,action='exclude',face='face-2')).status_code==303
    assert coverage(db,'general')['video']['legacy_only']==1
    assert ids['video'] not in directory(db,'people','general',('eagle',))[key]['suggestions']
    with db.engine.connect() as conn:
        inputs = person_portraits._origins(conn,{ids['eagle-general-video']})
    monkeypatch.setattr(person_portraits,'_inputs',lambda *_: ('a'*64,None,inputs))
    assert person_portraits.refresh(db,'general',None,1,None,None)=={'checked':0}


def test_worker_dense_retry_and_disable(review_library,tmp_path,monkeypatch):
    from types import SimpleNamespace
    from src.flowinone.catalog import face_index, face_jobs, album_face_model, video_face_scan
    app,db,ids,_ = review_library
    target,library = ids['video'],'a'*64
    with db.write_transaction() as conn:
        conn.exec_driver_sql("INSERT INTO face_auto_index VALUES (?,'general')",(library,))
    seen = []
    monkeypatch.setenv('FLOWINONE_FACE_MODEL_DIR',str(tmp_path))
    assert face_jobs.model_directory()==tmp_path
    monkeypatch.setattr(face_jobs.shutil,'which',lambda _: 'ffmpeg')
    monkeypatch.setattr(face_index,'inputs',lambda *_:{target})
    monkeypatch.setattr(video_face_scan,'indexed_root',lambda *_:(library,tmp_path))
    monkeypatch.setattr(album_face_model,'BuffaloFaceModels',lambda *a,**kw:SimpleNamespace())
    monkeypatch.setattr(face_index,'timed_frames',lambda root,row,ffmpeg,samples: seen.append(samples))
    monkeypatch.setattr(face_index,'observe',lambda *_:[])
    assert face_jobs.run(db,'general',library)['checked']==1
    assert seen==[3,24]
    assert face_jobs.run(db,'general',library)['checked']==0
    with db.write_transaction() as conn:
        conn.exec_driver_sql("UPDATE catalog_origins SET metadata_json=json_set(metadata_json,'$.source_fingerprint','next') WHERE catalog_item_id=?",(target,))
    assert face_jobs.run(db,'general',library)['checked']==1
    assert seen==[3,24,3,24]
    with db.write_transaction() as conn:
        conn.exec_driver_sql("DELETE FROM face_scan_inputs WHERE item_id=?",(target,))
    def cancel(*_):
        with db.write_transaction() as conn:
            conn.exec_driver_sql("DELETE FROM face_auto_index")
        return []
    monkeypatch.setattr(face_index,'observe',cancel)
    assert face_jobs.run(db,'general',library)['checked']==0
    with db.engine.connect() as conn:
        assert not conn.exec_driver_sql('SELECT 1 FROM face_scan_inputs WHERE item_id=?',(target,)).first()


def test_manual_update_retries_one_delayed_job(review_library):
    from src.flowinone.catalog import face_jobs
    from src.flowinone.resource_library.jobs import JobQueue

    _,db,_,_ = review_library
    with db.write_transaction() as conn:
        conn.exec_driver_sql("INSERT INTO face_auto_index VALUES (?,'general')",('a'*64,))
    face_jobs.enqueue(db)
    queue = JobQueue(db)
    job, = queue.list_active('catalog_face_index')
    future = '2099-01-01T00:00:00+00:00'
    with db.write_transaction() as conn:
        conn.exec_driver_sql("UPDATE processing_jobs SET status='retry',run_after=? WHERE id=?",(future,job['id']))
    face_jobs.enqueue(db)
    assert queue.get(job['id'])['run_after']==future
    face_jobs.enqueue(db,'general')
    active, = queue.list_active('catalog_face_index')
    assert active['id']==job['id'] and active['run_after']<future


def test_stable_person_registry(review_library):
    from src.flowinone.catalog.person_registry import refresh
    from src.flowinone.catalog.aliases import AliasService
    app,db,ids,key = review_library
    with db.write_transaction() as c:
        assert refresh(c,'general')==2
        assert refresh(c,'general')==2
        assert not c.exec_driver_sql('SELECT 1 FROM item_people').first()
    def people():
        return directory(db,'people','general',('eagle',),refresh=True)
    original = people()[key]['person_id']
    assert original
    AliasService(db).save('people','Taylor','New Name')
    assert people()[key]['person_id']==original
    assert people()[key]['label']=='New Name'
    ClassificationService(db).update(ids['video'],{'people':['Another']})
    assert all(r['person_id'] for r in people().values())


def test_conflicting_manual_identity_and_split(review_library):
    from src.flowinone.catalog.face_matching import set_reference
    from src.flowinone.catalog.face_rules import separations
    app,db,ids,key=review_library
    seed_faces(db,ids)
    client=app.test_client()
    page=BeautifulSoup(client.get('/faces/'+SCOPE).data,'html.parser')
    url=page.select_one('.face-people a')['href']
    csrf=page.select_one('input[name=csrf_token]')['value']
    rows=directory(db,'people','general',('eagle',))
    other=next(k for k in rows if k!=key)
    set_reference(db,rows[key],'face-0',False,True,CatalogService(db).catalog_revision())
    def edit(action,**kwargs):
        return client.post(url,data=dict(csrf_token=csrf,action=action,**kwargs))
    assert edit('identity',target=other).status_code==409
    assert edit('exclude',face='face-0').status_code==409
    with db.engine.connect() as conn:
        assert conn.exec_driver_sql('SELECT target FROM person_face_references').scalar()==key
        assert conn.exec_driver_sql('SELECT COUNT(*) FROM face_disputes').scalar()==2
        assert not conn.exec_driver_sql('SELECT target FROM face_clusters').scalar()
    assert edit('split',face='face-2').status_code==303
    with db.engine.connect() as conn:
        assert len(separations(conn,'general'))==1 and not separations(conn,'nsfw')
        assert conn.exec_driver_sql('SELECT count(*) FROM face_decision_log').scalar()>=4
        assert not conn.exec_driver_sql('SELECT 1 FROM face_separations WHERE mode=?',('nsfw',)).first()
    assert not directory(db,'people','general',('eagle',))[key]['suggestions'].get(ids['video'])


def test_cover_is_a_live_face_pointer(review_library):
    from src.flowinone.catalog.face_matching import set_reference
    from src.flowinone.catalog.person_portraits import selected_portraits,forget_choice
    from src.flowinone.catalog.portrait_references import _sources
    import json,base64
    app,db,ids,key=review_library
    seed_faces(db,ids)
    row=directory(db,'people','general',('eagle',))[key]
    set_reference(db,row,'face-0',False,False,CatalogService(db).catalog_revision(),cover_only=True)
    with db.engine.connect() as conn:
        assert not conn.exec_driver_sql('SELECT 1 FROM person_face_references').first()
    set_reference(db,row,'face-0',False,True,CatalogService(db).catalog_revision())
    with db.write_transaction() as conn:
        assert json.loads(conn.exec_driver_sql("SELECT content_json FROM catalog_artifacts WHERE artifact_type='person_pick'").scalar())=={'face_id':'face-0'}
        assert conn.exec_driver_sql('SELECT face_id FROM person_face_covers WHERE target=?',(key,)).scalar()=='face-0'
        assert not list(_sources(conn,row['face_items']))
        _,image,source=selected_portraits(conn,[row])[key]
        assert source=='indexed_cover'
        assert base64.b64decode(image)==conn.exec_driver_sql("SELECT jpeg FROM face_observations WHERE id='face-0'").scalar()
        forget_choice(conn,key)
        assert not conn.exec_driver_sql('SELECT 1 FROM person_face_covers').first()
        assert conn.exec_driver_sql('SELECT 1 FROM person_face_references').first()


@pytest.mark.parametrize('width',[1280,1440])
def test_conflict_desktop(review_library,width):
    from playwright.sync_api import sync_playwright,expect
    app,db,ids,key=review_library
    seed_faces(db,ids)
    ClassificationService(db).update(ids['video'],{'people':['Morgan']})
    client=app.test_client()
    soup=BeautifulSoup(client.get('/faces/'+SCOPE).data,'html.parser')
    group=soup.select_one('.face-people a')['href']
    token=soup.select_one('input[name=csrf_token]')['value']
    assert client.post(group,data=dict(csrf_token=token,action='identity',target=key)).status_code==303
    server=make_server('127.0.0.1',0,app,threaded=True)
    thread=Thread(target=server.serve_forever,daemon=True)
    thread.start()
    try:
        with sync_playwright() as pw:
            browser=pw.chromium.launch(channel='chrome')
            page=browser.new_page(viewport=dict(width=width,height=900))
            page.set_default_timeout(5000)
            page.goto(f'http://127.0.0.1:{server.server_port}/directory/people/{SCOPE}')
            page.get_by_text('身分衝突',exact=True).click()
            card=page.locator('.identity-conflict')
            expect(card).to_have_count(1)
            expect(card).to_contain_text('Morgan')
            assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
            stale=card.locator('input[name=token]').first.get_attribute('value')
            page.get_by_text('多人同作，保留署名').click()
            expect(card).to_have_count(0)
            assert client.post('/faces/conflicts/'+SCOPE,data=dict(csrf_token=token,token=stale,action='keep')).status_code==409
            page.get_by_text('已核對 1').click()
            page.get_by_text('重新核對').press('Enter')
            page.get_by_text('確認群組為 Morgan').click()
            expect(card).to_have_count(0)
            assert 'Morgan' in client.get(group).get_data(as_text=True)
            browser.close()
    finally:
        server.shutdown()
        thread.join()
    with db.engine.connect() as conn:
        assert conn.exec_driver_sql('SELECT target FROM face_clusters').scalar()!=key
        assert not conn.exec_driver_sql('SELECT 1 FROM item_people').first()


def test_dispute_never_overwrites_a_pinned_face(review_library):
    from src.flowinone.catalog.face_matching import set_reference
    app,db,ids,key=review_library
    seed_faces(db,ids)
    client=app.test_client()
    page=BeautifulSoup(client.get('/faces/'+SCOPE).data,'html.parser')
    csrf=page.select_one('input[name=csrf_token]')['value']
    people=directory(db,'people','general',('eagle',))
    other=next(k for k in people if k!=key)
    set_reference(db,people[key],'face-0',False,True,CatalogService(db).catalog_revision())
    blocked=client.post(page.select_one('.face-people a')['href'],
        data=dict(csrf_token=csrf,action='identity',target=other))
    assert blocked.status_code==409 and '查看身分衝突' in blocked.get_data(as_text=True)
    url='/faces/conflicts/'+SCOPE
    page=BeautifulSoup(client.get(url).data,'html.parser')
    assert page.select_one('img[alt=指定參考臉]')
    token=page.select_one('input[name=token]')['value']
    data=dict(csrf_token=csrf,action='resolve',target=other,token=token)
    assert client.post(url,data=data).status_code==409
    assert client.post(url.replace('general','nsfw'),data=data).status_code==409
    assert client.post(url,data=dict(data,target=key)).status_code==303
    with db.engine.connect() as conn:
        assert conn.exec_driver_sql('SELECT target FROM face_clusters').scalar()==key
        assert conn.exec_driver_sql('SELECT target FROM person_face_references').scalar()==key
        assert conn.exec_driver_sql('SELECT face_id FROM person_face_covers').scalar()=='face-0'


@pytest.mark.parametrize('width', [1280, 1440])
def test_album_rollout_collection_and_search_desktop(review_library, width, monkeypatch, tmp_path):
    from urllib.parse import urlsplit
    from playwright.sync_api import sync_playwright, expect
    from src.flowinone.catalog import album_rollout as rollout

    app, db, ids, key = review_library
    seed_faces(db, ids)
    with db.write_transaction() as conn:
        conn.exec_driver_sql('INSERT INTO catalog_album_members VALUES (?,?)',
                             (ids['eagle-general-album'], ids['eagle-general-image']))
        CatalogService.mark_browse_data_changed(db, connection=conn)
    assert app.test_client().get('/faces/'+SCOPE).status_code == 200
    with db.engine.connect() as conn:
        original = conn.exec_driver_sql("SELECT cluster FROM face_members WHERE face='face-1'").scalar_one()
        before = rollout.signature(conn, 'general')

    # Fix the proposed split independently of the model and scoring thresholds.
    catalog = CatalogService(db)
    score = dict(decided=1, within=1, macro=1)
    plan = dict(mode='general', revision=catalog.catalog_revision(), before=before,
                moves=[('face-1', original, 'split')], created=['split'], pairs=[],
                report=dict(old=score, new=score))
    monkeypatch.setattr(rollout, 'preview', lambda db, mode: plan)
    monkeypatch.setenv('FLOWINONE_DB_BACKUP_DIR', str(tmp_path/'backups'))

    def run(flag):
        revision = catalog.catalog_revision()
        result = app.test_cli_runner().invoke(args=['catalog-tune-albums', '--mode', 'general', flag])
        assert result.exit_code == 0, result.output
        assert catalog.catalog_revision() != revision

    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel='chrome')
            page = browser.new_page(viewport=dict(width=width, height=900))
            page.set_default_timeout(5000)
            base = f'http://127.0.0.1:{server.server_port}'

            def check(expected):
                page.goto(base+'/collections/'+key+'/'+SCOPE)
                page.get_by_role('link', name='人臉群組', exact=True).click()
                cards = page.locator('[data-identity]')
                expect(cards).to_have_count(len(expected))
                groups = {card.locator('[name=cluster]').input_value():
                          set(card.locator('[name=face]').evaluate_all('els => els.map(e => e.value)'))
                          for card in cards.all()}
                assert groups == expected

                page.goto(base+'/faces/'+SCOPE+'&minimum=1')
                search = page.get_by_role('searchbox', name='搜尋人物')
                search.fill('Taylor')
                with page.expect_navigation():
                    search.press('Enter')
                links = page.locator('.face-people a')
                expect(links).to_have_count(len(expected))
                assert {urlsplit(link.get_attribute('href')).path for link in links.all()} == {
                    f'/faces/{group}/' for group in expected}

            together = {original: {'face-0', 'face-1'}}
            check(together)
            run('--apply')
            check({original: {'face-0'}, 'split': {'face-1'}})
            run('--rollback')
            check(together)
            browser.close()
    finally:
        server.shutdown()
        thread.join()


def test_album_rollout_preserves_manual_groups_and_reverses(review_library):
    from src.flowinone.catalog import album_rollout as rollout
    app,db,ids,_ = review_library
    seed_faces(db,ids)
    client = app.test_client()
    assert client.get('/faces/'+SCOPE).status_code==200
    with db.engine.connect() as conn:
        old = conn.exec_driver_sql("SELECT cluster FROM face_members WHERE face='face-1'").scalar_one()
        signature = rollout.signature(conn,'general')
    score = dict(decided=1,within=1,macro=1)
    plan = dict(mode='general',revision=CatalogService(db).catalog_revision(),before=signature,
        moves=[('face-1',old,'created')],created=['created'],pairs=[],report=dict(old=score,new=score))
    catalog = CatalogService(db)
    rollout.publish(db, dict(plan, moves=[]))
    assert catalog.catalog_revision() == plan['revision']
    rollout.publish(db,plan)
    applied = catalog.catalog_revision()
    assert applied != plan['revision']
    with pytest.raises(ValueError, match='catalog changed'):
        rollout.publish(db,plan)
    assert catalog.catalog_revision() == applied
    with db.write_transaction() as conn:
        conn.exec_driver_sql("UPDATE face_clusters SET label='Manual' WHERE id='created'")
    with pytest.raises(ValueError,match='manual'):
        rollout.rollback(db,'general')
    assert catalog.catalog_revision() == applied
    with db.write_transaction() as conn:
        conn.exec_driver_sql("UPDATE face_clusters SET label='' WHERE id='created'")
    rollout.rollback(db,'general')
    assert catalog.catalog_revision() != applied
    with db.engine.connect() as conn:
        assert signature==rollout.signature(conn,'general')
        assert not rollout.head(conn,'general')
    assert client.get('/faces/conflicts/'+SCOPE+'&tab=similar').status_code==200


def test_album_review_pairs_and_old_group_link_are_scoped(review_library):
    from src.flowinone.catalog import album_rollout as rollout
    app,db,ids,_ = review_library
    seed_faces(db,ids)
    client=app.test_client()
    client.get('/faces/'+SCOPE)
    with db.write_transaction() as conn:
        key = conn.exec_driver_sql("SELECT cluster FROM face_members WHERE face='face-1'").scalar_one()
        pair = []
        for item in (ids['album'],ids['eagle-general-album']):
            conn.exec_driver_sql('INSERT INTO catalog_album_members VALUES (?,?)',(item,ids['eagle-general-image']))
            pair.append((item,'face-1'))
        rollout.save(conn,'album-grouping:general',dict(redirects={'old':key},pairs=[pair]))
        CatalogService.mark_browse_data_changed(db,connection=conn)
    old = client.get('/faces/old/'+SCOPE)
    assert old.status_code==302 and key in old.location
    assert client.get('/faces/old/?mode=nsfw&source=eagle').status_code==404
    url='/faces/conflicts/'+SCOPE+'&tab=similar'
    assert len(BeautifulSoup(client.get(url).data,'html.parser').select('article img'))==2
    CatalogService(db).record_event(ids['album'],'hide')
    assert not BeautifulSoup(client.get(url).data,'html.parser').select('article img')


def test_auto_album_new_edit_delete_and_lock(review_library,monkeypatch):
    import numpy as np
    from src.flowinone.catalog import face_jobs,face_index,face_clusters
    from src.flowinone.catalog.video_face_candidates import SOURCE_REVISION
    from src.flowinone.catalog.face_rules import record
    app,db,ids,key=review_library
    seed_faces(db,ids)
    library='a'*64
    monkeypatch.setattr(face_jobs.shutil,'which',lambda _: 'ffmpeg')
    monkeypatch.setattr(face_index,'refresh',lambda *args,**kw: dict(checked=0,errors=0))
    def run():
        return face_jobs.run(db,'general',library)['albums']

    def add(n,album):
        with db.write_transaction() as conn:
            item=CatalogSyncService(db)._upsert(conn,identity_key=f'page{n}',source_kind='eagle',
                source_key=f'page{n}',item_type='image',title='Page',detail_uri='/image/',
                thumbnail_ref='',metadata={'folders':['watch'],'source_fingerprint':'rev'})
            conn.exec_driver_sql('INSERT INTO catalog_album_members VALUES (?,?)',(album,item))
            conn.exec_driver_sql(f"""INSERT INTO face_scan_inputs SELECT i.id,?,o.source_key,
                {SOURCE_REVISION},?,1 FROM catalog_items i JOIN catalog_origins o ON o.catalog_item_id=i.id
                WHERE i.id=?""",(library,face_index.MODEL,item))
            v=np.zeros(512,dtype='<f4')
            v[:2]=[np.cos(n*.23),np.sin(n*.23)]
            conn.exec_driver_sql("""INSERT INTO face_observations SELECT ?,?,?,quality,1,NULL,bbox,jpeg
                FROM face_observations WHERE id='face-1'""",(f'new{n}',item,v.tobytes()))
            CatalogService.mark_browse_data_changed(db,connection=conn)
    with db.write_transaction() as conn:
        conn.exec_driver_sql("INSERT INTO face_auto_index VALUES (?,'general')",(library,))
    def groups():
        return {r.id:r.cluster for r in face_clusters.grouped(db,'general') if r.id.startswith('new')}
    add(0,ids['album'])
    add(1,ids['album'])
    assert not groups()
    assert run()['assigned']==2
    original=groups()
    assert len(set(original.values()))==1
    assert run()['changed']==0
    add(2,ids['album'])
    assert run()['changed']==1 and groups()['new2']==original['new0']
    with db.write_transaction() as conn:
        record(conn,'general','lock',cluster=original['new0'])
    add(3,ids['album'])
    assert run()['assigned']==1 and groups()['new3']!=original['new0']
    assert groups()['new1']==original['new0']
    add(-1,ids['eagle-general-album'])
    add(-2,ids['eagle-general-album'])
    assert run()['assigned']==2
    client=app.test_client()
    page=client.get('/faces/conflicts/'+SCOPE+'&tab=similar')
    assert len(BeautifulSoup(page.data,'html.parser').select('article img'))==2
    assert groups()['new-1']!=original['new0']
    CatalogService(db).record_event(ids['album'],'hide')
    assert run()['removed']==1
    assert run()['assigned']==0
