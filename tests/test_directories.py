import re
from threading import Thread

from bs4 import BeautifulSoup
import pytest
from werkzeug.serving import make_server

from src.flowinone.catalog.browse import CatalogService
from src.flowinone.catalog.classification import ClassificationService
from test_video_channel import channel_library  # noqa: F401

pytestmark = pytest.mark.parametrize('channel_library', ['video'], indirect=True)
SCOPE = '?mode=general&source=local'


@pytest.fixture
def library(channel_library):
    app, db, ids, *_ = channel_library
    service = ClassificationService(db)
    service.update(ids['local-general-video'], {'people': ['Alex'], 'topics': ['Trail'], 'country': ['Japan']})
    service.update(ids['local-general-image'], {'people': ['Alex', 'Sam']})
    service.update(ids['eagle-general-video'], {'people': ['Outside']})
    with db.write_transaction() as conn:
        conn.exec_driver_sql("INSERT INTO people VALUES ('p1','Alex','named','{}','now','now')")
        conn.exec_driver_sql("INSERT INTO item_people VALUES (?, 'p1',1,'user','now')", (ids['local-general-video'],))
    return app, db, ids


def test_directory_scope(library):
    from src.flowinone.catalog.aliases import AliasService
    app, db, ids = library
    client = app.test_client()
    AliasService(db).save('people', 'Other Name', 'Alex')
    alias = BeautifulSoup(client.get('/directory/people/' + SCOPE + '&q=Other').data, 'html.parser')
    assert [x.text for x in alias.select('.directory-grid strong')] == ['Alex']
    for kind in ['people','series','topics','countries','studios','manual','smart','favorites']:
        response = client.get('/directory/' + kind + '/' + SCOPE)
        assert response.status_code == 200, response.data[:300]
        if kind == 'people':
            soup = BeautifulSoup(response.data, 'html.parser')
            assert [x.text for x in soup.select('.directory-grid strong')] == ['Alex', 'Sam']
            link = soup.select_one('.directory-grid a')['href']
            assert 'dir-people-general-p1' in link
            result = client.get(link)
            assert result.status_code == 200
            assert len(BeautifulSoup(result.data,'html.parser').select('[data-navigator-item]')) == 2
            assert client.get(link.replace('source=local','source=eagle')).status_code == 404


@pytest.mark.parametrize('width', [1280, 1440])
def test_directory_desktop(library, width):
    from playwright.sync_api import sync_playwright, expect
    app, db, ids = library
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f'http://127.0.0.1:{server.server_port}'
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(channel='chrome', headless=True)
            page = browser.new_page(viewport={'width':width,'height':900})
            page.set_default_timeout(4000)
            video = ids['eagle-nsfw-video']
            ClassificationService(db).update(video, {'browse_mode': ['NSFW'], 'people': ['Demo performer']})
            page.goto(base + '/directory/people/?mode=nsfw')
            page.locator('.directory-grid a', has_text='Demo performer').click()
            expect(page.locator('#collection-heading')).to_have_text('Demo performer')
            page.locator(f'#item-{video} a.gallery-card-media').click()
            expect(page.locator(f'[data-video-watch="{video}"] video')).to_be_visible()
            assert '/watch/' + video + '/' in page.url
            assert 'mode=nsfw' in page.locator('.video-watch-stage video').get_attribute('src')
            page.locator('.video-watch-back').click()
            expect(page.locator('#collection-heading')).to_have_text('Demo performer')
            page.goto(base + '/home/general/?source=local')
            page.get_by_role('link', name='人物目錄', exact=True).click()
            page.get_by_role('button', name='收藏 Sam', exact=True).click()
            page.get_by_label('只看收藏').check()
            page.locator('main form[role=search] button').click()
            expect(page.locator('.directory-grid strong')).to_have_text(['Sam'])
            page.get_by_label('只看收藏').uncheck()
            page.locator('main form[role=search] button').click()
            page.locator('.directory-grid a').first.click()
            expect(page.locator('#collection-heading')).to_have_text('Alex')
            expect(page.locator('[data-navigator-item]')).to_have_count(2)
            page.locator('#navigator-q').fill('video')
            page.locator('#navigator-q').press('Enter')
            expect(page.locator('[data-navigator-item]')).to_have_count(1)
            page.get_by_text('選擇封面', exact=True).click()
            page.locator('[name=zoom]').first.press('ArrowRight')
            page.get_by_text('設為封面', exact=True).first.click()
            expect(page.locator('.directory-profile img')).to_have_attribute('style', re.compile(r'zoom:1\.1'))
            page.get_by_text('返回目錄', exact=False).first.click()
            page.locator('main nav a', has_text='手動集合').click()
            page.get_by_label('集合名稱').fill('Best')
            page.get_by_text('建立手動集合', exact=True).click()
            works = [ids['local-general-'+k] for k in ['album','video','image']]
            for item in works:
                card = page.locator(f'[data-work="{item}"]')
                card.get_by_text('加入', exact=True).click()
                expect(card).to_contain_text('已加入')
            page.get_by_text('整理作品', exact=True).click()
            page.locator(f'[data-work="{works[1]}"] [value=up]').click()
            page.get_by_text('返回集合', exact=True).click()
            expect(page.locator('#collection-heading')).to_have_text('Best')
            assert page.locator('[data-navigator-item]').evaluate_all(
                'els => els.map(e => e.dataset.navigatorItem)') == [works[1], works[0], works[2]]
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            browser.close()
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def test_explicit_membership_and_cover_validation(library):
    app, db, ids = library
    client = app.test_client()
    soup = BeautifulSoup(client.get('/directory/manual/' + SCOPE).data, 'html.parser')
    token = soup.select_one('input[name=csrf_token]')['value']
    url = '/directory/manual/new/' + SCOPE
    assert client.post(url, data={'label':'Empty'}).status_code == 403
    create = dict(csrf_token=token, label='Manual')
    result = client.post(url, data=create)
    assert result.status_code == 303
    assert client.post(url, data=create).status_code == 409
    editor = result.location
    key = editor.split('/')[2]
    detail = '/collections/' + key + '/' + SCOPE
    video, image, other = (ids[k] for k in ['local-general-video','local-general-image','eagle-general-video'])

    def change(action, item=None, **kw):
        return client.post(editor, data=dict(csrf_token=token, action=action, item=item or '', **kw))

    assert change('add', other).status_code == 400
    assert change('cover', video).status_code == 400
    for item in [video, image, video]:
        assert change('add', item).status_code == 303
    assert change('cover', image, zoom='nan').status_code == 400
    assert change('cover', image).status_code == 303
    assert change('up', video).status_code == 400
    assert change('down', video).status_code == 303
    with db.engine.connect() as conn:
        assert conn.exec_driver_sql('SELECT item_id FROM manual_collection_items ORDER BY position').scalars().all() == [image, video]
        assert conn.exec_driver_sql('SELECT cover_id FROM directory_preferences').scalar() == image
    CatalogService(db).record_event(image, 'hide')
    assert change('remove', image).status_code == 400
    assert len(BeautifulSoup(client.get(detail).data,'html.parser').select('[data-navigator-item]')) == 1
    CatalogService(db).record_event(image, 'unhide')
    assert change('remove', image).status_code == 303
    assert change('edit', label='Renamed').status_code == 303
    assert 'Renamed' in client.get(detail).text
    assert change('delete').status_code == 400
    assert change('delete', confirm='yes').status_code == 303
    assert client.get(detail).status_code == 404
    assert CatalogService(db).get(video)['id'] == video


def test_scoped_face_cover_and_fallback(library):
    app, db, ids = library
    album, photo = ids['eagle-general-album'], ids['eagle-general-image']
    with db.write_transaction() as conn:
        conn.exec_driver_sql("INSERT INTO item_people VALUES (?, 'p1',1,'user','now')", (album,))
        conn.exec_driver_sql("INSERT OR REPLACE INTO catalog_sync_state(source_kind,source_signature,status,synced_at) VALUES ('eagle','library','ready','now')")
        conn.exec_driver_sql("INSERT INTO catalog_album_members VALUES (?,?)", (album, photo))
        conn.exec_driver_sql("INSERT INTO catalog_album_face_profiles VALUES (?,'library','group','grouped',3,3,3,0)", (album,))
        conn.exec_driver_sql("INSERT INTO album_face_crops VALUES (?,'eagle-general-image',80,35,25,3)", (album,))
    client = app.test_client()

    def frame(source):
        soup = BeautifulSoup(client.get('/directory/people/?mode=general&source='+source).data,'html.parser')
        return soup.find('strong',string='Alex').parent.img['style']

    assert 'zoom:3' in frame('eagle')
    assert 'zoom:1' in frame('local')
    with db.write_transaction() as conn:
        conn.exec_driver_sql("INSERT INTO people VALUES ('p2','Jane','named','{}','now','now')")
        conn.exec_driver_sql("INSERT INTO item_people VALUES (?, 'p2',1,'user','now')", (album,))
    CatalogService.mark_browse_data_changed(db)
    assert 'zoom:1' in frame('eagle')


def test_dimensions_and_smart_favorites(library):
    from src.flowinone.catalog.smart_collections import SmartCollectionService, empty_rules
    app, db, ids = library
    service = ClassificationService(db)
    service.update(ids['local-general-video'], {'studio': ['West']})
    with db.write_transaction() as conn:
        conn.exec_driver_sql("INSERT INTO catalog_series VALUES ('series-demo','Demo','video','episode','now')")
        conn.exec_driver_sql("INSERT INTO catalog_series_members VALUES (?,'series-demo',1,2)", (ids['local-general-video'],))
    SmartCollectionService(db).save('Videos', 'general', '', {**empty_rules(), 'keywords':['video']})
    client = app.test_client()
    for kind, label in [('smart','Videos'), ('studios','West'), ('topics','Trail'), ('series','Demo'), ('countries','Japan')]:
        url = '/directory/' + kind + '/' + SCOPE
        soup = BeautifulSoup(client.get(url).data, 'html.parser')
        card = soup.find('strong', string=label).find_parent('article')
        assert client.get(card.a['href'], follow_redirects=True).status_code == 200
        token = card.form.select_one('input[name=csrf_token]')['value']
        assert client.post(card.form['action'], data=dict(csrf_token=token)).status_code == 303
        assert label in client.get(url + '&favorite=1').text
    favorites = BeautifulSoup(client.get('/directory/favorites/' + SCOPE).data, 'html.parser')
    assert {x.text for x in favorites.select('.directory-grid strong')} == {'Videos','West','Trail','Demo','Japan'}


def test_namesakes_paging_and_revision(library):
    app, db, ids = library
    with db.write_transaction() as conn:
        conn.exec_driver_sql("INSERT INTO people VALUES ('p2','Alex','named','{}','now','now')")
        conn.exec_driver_sql("INSERT INTO item_people VALUES (?, 'p2',1,'user','now')", (ids['local-general-album'],))
    client = app.test_client()
    url = '/directory/people/' + SCOPE + '&order=name'
    result = BeautifulSoup(client.get(url).data, 'html.parser')
    cards = [a for a in result.select('.directory-grid a') if a.strong.text == 'Alex']
    assert len(cards) == 3
    assert len({c['href'] for c in cards}) == 3
    service = ClassificationService(db)
    service.update(ids['local-general-image'], {'people': [f'Creator {n:02d}' for n in range(60)]})
    page = BeautifulSoup(client.get(url).data, 'html.parser')
    assert len(page.select('.directory-grid article')) == 48
    second = BeautifulSoup(client.get(page.find('a', string='下一頁')['href']).data, 'html.parser')
    assert len(second.select('.directory-grid article')) == 15
    assert second.select('.directory-grid strong')[-1].text == 'Creator 59'
    assert not BeautifulSoup(client.get(url + '&q=Sam').data, 'html.parser').select('.directory-grid article')


def test_builtin_favorite_roundtrip(library):
    app, db, ids = library
    client = app.test_client()
    page = BeautifulSoup(client.get('/collections/general-all/' + SCOPE, follow_redirects=True).data, 'html.parser')
    form = page.select_one('.directory-star').parent
    data = {i['name']:i['value'] for i in form.select('input[name]')}
    saved = client.post(form['action'], data=data, follow_redirects=True)
    assert BeautifulSoup(saved.data, 'html.parser').select_one('.directory-star')['aria-pressed'] == 'true'
    url = '/directory/favorites/' + SCOPE
    favorites = BeautifulSoup(client.get(url).data, 'html.parser')
    card = favorites.select_one('.directory-grid article')
    assert card.strong.text == '日常與學習'
    form = card.form
    data = {i['name']:i['value'] for i in form.select('input[name]')}
    result = client.post(form['action'], data=data, follow_redirects=True)
    assert result.request.path == '/directory/favorites/'
    assert not BeautifulSoup(result.data, 'html.parser').select('.directory-grid article')


def test_solo_portrait_without_group(library):
    app, db, ids = library
    photo, album = ids['eagle-general-image'], ids['eagle-general-album']
    with db.write_transaction() as conn:
        conn.exec_driver_sql("INSERT OR REPLACE INTO catalog_sync_state(source_kind,source_signature,status,synced_at) VALUES ('eagle','library','ready','now')")
        conn.exec_driver_sql("INSERT INTO item_people VALUES (?, 'p1',1,'user','now')", (album,))
        conn.exec_driver_sql("INSERT INTO catalog_album_members VALUES (?,?)", (album, photo))
        conn.exec_driver_sql("INSERT INTO catalog_album_face_profiles VALUES (?,'library',NULL,'unmatched',3,3,3,0)", (album,))
        conn.exec_driver_sql("INSERT INTO album_face_crops VALUES (?,'eagle-general-image',80,35,25,3)", (album,))
    page = app.test_client().get('/directory/people/?mode=general&source=eagle')
    assert 'zoom:3' in BeautifulSoup(page.data,'html.parser').find('strong',string='Alex').parent.img['style']


def _seed_portraits(db, items):
    import base64
    import json
    from io import BytesIO
    from PIL import Image
    from src.flowinone.catalog.video_face_candidates import SOURCE_REVISION

    images = []
    with db.write_transaction() as conn:
        conn.exec_driver_sql("INSERT OR REPLACE INTO catalog_sync_state(source_kind,source_signature,status,synced_at) VALUES ('eagle','library','ready','now')")
        for n, (item, score, single) in enumerate(items):
            stream = BytesIO()
            Image.new('RGB', (80, 80), (20 * n, 80, 100)).save(stream, 'JPEG')
            encoded = base64.b64encode(stream.getvalue()).decode('ascii')
            images.append('data:image/jpeg;base64,' + encoded)
            origin, revision = conn.exec_driver_sql(f"""SELECT o.source_key, {SOURCE_REVISION}
                FROM catalog_origins o JOIN catalog_items i ON i.id=o.catalog_item_id
                WHERE o.source_kind='eagle' AND i.id=?""", (item,)).one()
            data = json.dumps([dict(image=encoded, score=score, single=single)])
            conn.exec_driver_sql("""INSERT INTO catalog_artifacts
                (id,catalog_item_id,artifact_type,content_text,content_json,provider,version,input_fingerprint,created_at)
                VALUES (?,?,'person_portraits',?,?,'library','1',?,'now')""", (str(n), item, origin, data, revision))
        CatalogService.mark_browse_data_changed(db, connection=conn)
    return images


def test_best_portrait_follows_visible_credits_and_source_revision(library):
    app, db, ids = library
    service = ClassificationService(db)
    video, image = ids['eagle-general-video'], ids['eagle-general-image']
    service.update(image, {'people': ['Outside']})
    previews = _seed_portraits(db, [(video, 2, True), (image, 1, True)])
    client = app.test_client()

    def cover():
        soup = BeautifulSoup(client.get('/directory/people/?mode=general&source=eagle').data, 'html.parser')
        return soup.find('strong',string='Outside').parent.img['src']

    assert cover() == previews[0]
    CatalogService(db).record_event(video, 'hide')
    assert cover() == previews[1]
    CatalogService(db).record_event(video, 'unhide')
    service.update(video, {'people': ['Outside','Other']})
    assert cover() == previews[1]
    with db.write_transaction() as conn:
        conn.exec_driver_sql("""UPDATE catalog_origins SET metadata_json=json_set(metadata_json,
            '$.source_fingerprint','replaced') WHERE catalog_item_id=?""", (image,))
        CatalogService.mark_browse_data_changed(db, connection=conn)
    assert not cover().startswith('data:')


@pytest.mark.parametrize('width', [1280, 1440])
def test_person_portraits_desktop(library, width):
    from playwright.sync_api import sync_playwright, expect
    app, db, ids = library
    image, video = ids['eagle-general-image'], ids['eagle-general-video']
    ClassificationService(db).update(image, {'people':['Outside', 'Co-star']})
    solo, shared = _seed_portraits(db, [(video,1,True), (image,2,False)])
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(channel='chrome', headless=True)
            page = browser.new_page(viewport={'width':width,'height':900})
            page.goto(f'http://127.0.0.1:{server.server_port}/directory/people/?mode=general&source=eagle')
            star = page.locator('.directory-grid a', has_text='Co-star')
            auto = page.locator('.directory-grid a', has_text='Outside').locator('img')
            expect(auto).to_have_attribute('src', solo)
            assert auto.evaluate('async img=>{await img.decode();return img.naturalWidth}') == 80
            assert not star.locator('img').get_attribute('src').startswith('data:')
            star.click()
            page.get_by_text('選擇封面', exact=True).click()
            page.get_by_role('button', name='設為人物封面').click()
            expect(page.locator('.directory-profile img')).to_have_attribute('src', shared)
            page.reload()
            expect(page.locator('.directory-profile img')).to_have_attribute('src', shared)
            page.get_by_text('選擇封面', exact=True).click()
            page.get_by_text('恢復自動封面', exact=True).click()
            page.get_by_text('返回集合', exact=True).click()
            expect(page.locator('.directory-profile img')).not_to_have_attribute('src', shared)
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            browser.close()
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def test_offline_portrait_refresh_without_groups(library, tmp_path, monkeypatch):
    from types import SimpleNamespace
    from src.flowinone.catalog import album_face_model, person_portraits, video_face_scan

    cv = pytest.importorskip('cv2')
    np = pytest.importorskip('numpy')
    app, db, ids = library
    _seed_portraits(db, [])
    with db.write_transaction() as conn:
        conn.exec_driver_sql("""UPDATE catalog_origins SET metadata_json=json_set(metadata_json,
            '$.source_fingerprint','v1') WHERE catalog_item_id=?""", (ids['eagle-general-video'],))
    face = np.array([60, 60, 110, 110, 90, 95, 130, 95, 0, 0, 0, 0, 0, 0, .95])
    model = SimpleNamespace(cv=cv, np=np, detect=lambda frame: [])
    monkeypatch.setattr(album_face_model, 'BuffaloFaceModels', lambda *a, **kw: model)
    monkeypatch.setattr(video_face_scan, 'indexed_root', lambda *_: ('library', tmp_path))
    monkeypatch.setattr(person_portraits, '_frames', lambda *_: [np.zeros((250, 250, 3), np.uint8)])
    args = (db, 'general', tmp_path, 1, 'ffmpeg', lambda *_: None)
    assert person_portraits.refresh(*args) == {'checked': 1, 'with_faces': 0, 'errors': 0}
    assert person_portraits.refresh(*args) == {'checked': 0}
    model.detect = lambda frame: [face]
    assert person_portraits.refresh(*args, retry_missing=True) == {'checked': 1, 'with_faces': 1, 'errors': 0}
    assert person_portraits.refresh(*args, retry_missing=True) == {'checked': 0}
    page = app.test_client().get('/directory/people/?mode=general&source=eagle')
    card = BeautifulSoup(page.data, 'html.parser').find('strong', string='Outside').parent
    assert card.img['src'].startswith('data:image/jpeg;base64,')
