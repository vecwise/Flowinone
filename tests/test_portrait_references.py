"""Cover-based retrieval must not publish identities or become a new search target."""
from threading import Thread
from types import SimpleNamespace

import pytest
from werkzeug.serving import make_server

from src.flowinone.catalog import album_face_model, portrait_references
from src.flowinone.catalog.browse import CatalogService
from src.flowinone.catalog.directories import directory
from src.flowinone.catalog.face_matching import set_reference
from src.flowinone.catalog.person_portraits import choose, choices
from src.flowinone.catalog.user_state import user_state_transaction
from test_directories import _seed_portraits
from test_person_suggestions import review_library, seed_faces, SCOPE  # noqa: F401
from test_video_channel import channel_library  # noqa: F401

pytestmark = pytest.mark.parametrize('channel_library', ['video'], indirect=True)


@pytest.fixture
def covers(review_library, tmp_path, monkeypatch):
    app, db, ids, key = review_library
    seed_faces(db, ids)
    _seed_portraits(db, [(ids['eagle-general-video'],2,True)])
    with db.write_transaction() as c:
        c.exec_driver_sql("UPDATE catalog_sync_state SET source_signature=? WHERE source_kind='eagle'", ('a'*64,))
        c.exec_driver_sql("UPDATE catalog_artifacts SET provider=? WHERE artifact_type='person_portraits'", ('a'*64,))
    np = pytest.importorskip('numpy')
    cv = pytest.importorskip('cv2')
    # Reproduce a tight crop that only detects after adding a 16-pixel border.
    model = SimpleNamespace(cv=cv, np=np, detect=lambda img: [1] if img.shape[0]==112 else [],
                            encode=lambda *_: np.eye(1,512,dtype=np.float32)[0])
    monkeypatch.setattr(album_face_model,'BuffaloFaceModels',lambda *args, **kwargs: model)
    assert portrait_references.refresh(db,'general',tmp_path)==dict(checked=1,encoded=1)
    assert portrait_references.refresh(db,'general',tmp_path)==dict(checked=0,encoded=0)
    return app,db,ids,key


def test_reference_priority_and_stale_covers(covers):
    app,db,ids,key = covers

    def current():
        return directory(db,'people','general',('eagle',))[key]

    row = current()
    assert row['reference_source']=='auto_cover'
    assert set(row['suggestions'])=={ids['video'],ids['eagle-general-image']}
    assert all(s['evidence']['cover_source']=='auto_cover' for s in row['suggestions'].values())
    with user_state_transaction(db) as c:
        choose(c,row,choices(c,row)[0]['token'])
    assert current()['reference_source']=='manual_cover'
    with user_state_transaction(db) as c:
        c.exec_driver_sql('UPDATE face_observations SET single_subject=1')
    assert current()['reference_source']=='verified_pair'
    set_reference(db,current(),'face-0',False,False,CatalogService(db).catalog_revision())
    assert current()['reference_source']=='pinned'
    set_reference(db,current(),'face-0',True,False,CatalogService(db).catalog_revision())
    with user_state_transaction(db) as c:
        c.exec_driver_sql('DELETE FROM face_observations WHERE item_id=?',(ids['eagle-general-video'],))
    assert current()['reference_source']=='manual_cover'
    with user_state_transaction(db) as c:
        c.exec_driver_sql("""UPDATE catalog_origins SET metadata_json=json_set(metadata_json,
            '$.source_fingerprint','replaced') WHERE catalog_item_id=?""",(ids['eagle-general-video'],))
    assert 'reference_source' not in current()
    assert not current()['suggestions']


@pytest.mark.parametrize('width',[1280,1440])
def test_cover_reference_desktop(covers,width):
    from playwright.sync_api import sync_playwright, expect
    app,db,ids,key = covers
    server = make_server('127.0.0.1',0,app,threaded=True)
    thread = Thread(target=server.serve_forever,daemon=True)
    thread.start()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(channel='chrome')
            page = browser.new_page(viewport=dict(width=width,height=900))
            page.set_default_timeout(6000)
            url = f'http://127.0.0.1:{server.server_port}/directory/{key}/suggestions/{SCOPE}'
            page.goto(url)
            expect(page.locator('.review-grid small',has_text='依人物封面比對')).to_have_count(2)
            src = page.locator('.directory-profile img').get_attribute('src')
            expect(page.locator('.face-pair img[alt=參考臉]').first).to_have_attribute('src',src)
            assert page.locator('.face-pair img').evaluate_all('async imgs=>{await Promise.all(imgs.map(i=>i.decode()));return imgs.every(i=>i.naturalWidth>0)}')
            assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
            for enabled in (False,True):
                page.get_by_text('管理參考臉',exact=True).click()
                page.get_by_label('缺少其他參考時用此封面比對').set_checked(enabled)
                page.get_by_text('設為人物封面',exact=True).click()
                page.get_by_text('待確認 2' if enabled else '待確認 0',exact=True).click()
                expect(page.locator('.face-pair')).to_have_count(2 if enabled else 0)
            expect(page.get_by_text('依人物封面比對 · 手動選擇')).to_be_visible()
            with db.engine.connect() as c:
                for table in ('item_people','person_face_references','person_work_suggestions'):
                    assert not c.exec_driver_sql('SELECT 1 FROM '+table).first()
            browser.close()
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
