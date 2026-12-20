"""Navigator entries have independent URL state and a shared settings store."""
from urllib.parse import parse_qs, urlsplit

from bs4 import BeautifulSoup
from playwright.sync_api import expect

from src.flowinone.catalog.modes import ModeService
from src.flowinone.catalog.query import CatalogQuery
from src.flowinone.catalog.browse import CatalogService
from src.flowinone.catalog.sync import CatalogSyncService
from src.flowinone.resource_library.database import get_resource_database
from test_workbench_navigation import navigation
from test_shell_desktop import desktop


def test_default_classification_and_music_overlap(tmp_path):
    db = get_resource_database(tmp_path / 'navigation.db', migrate=True)
    sync = CatalogSyncService(db)
    modes = ModeService(db)
    with db.write_transaction() as conn:
        ids = [sync._upsert(conn, identity_key=str(i), source_kind='bookmarks' if path else 'eagle',
            source_key=str(i), item_type='image', title='Image', metadata={'folder_path':path},
            tags=[('nsfw','bookmarks'),('music','bookmarks')] if path else [])
            for i,path in enumerate(('Root / HIN / music','Root / Music / More','Root / behind',''))]
    assert modes.matching_ids(ids,'nsfw') == {ids[0],ids[3]}
    assert modes.matching_ids(ids,'general') == {ids[1],ids[2]}
    assert modes.matching_ids(ids,'music') == {ids[1]}
    for mode, index in [('nsfw',0),('general',1)]:
        query = CatalogQuery.create(sources=['bookmarks'],bookmark_group='music',mode=mode)
        assert CatalogService(db).matching_ids(query,ids) == {ids[index]}
    modes.save_rules(modes.rules(), {'nsfw':'Root / behind','music':'HIN'})
    assert modes.matching_ids(ids,'nsfw') == {ids[2],ids[3]}
    assert modes.matching_ids(ids,'music') == {ids[0]}


def test_navigation_settings_desktop(desktop):
    page, width = desktop
    def args():
        return parse_qs(urlsplit(page.url).query)
    task = page.frame_locator('dialog.workspace iframe')
    def goto(key):
        if page.locator('dialog.workspace').is_visible():
            page.locator('[data-workspace-close]').click()
        page.locator(f'.nav-links [data-entry="{key}"]').click()
        expect(page.locator('.nav-links [aria-current=page]')).to_have_attribute('data-entry',key)
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    def settings():
        page.locator('.app-settings').click()
        page.get_by_role('tab', name='瀏覽設定').click()
        page.get_by_role('link', name='導覽列設定').click()
        expect(task.locator('#nav-rows')).to_be_visible()
    assert page.goto('/home/').ok
    goto('album')
    assert args()['mode']==['nsfw'] and set(args()['source'])=={'bookmarks','eagle'}
    expect(page.locator('#media-browse-scope')).to_have_count(0)
    goto('video')
    assert args()['mode']==['nsfw'] and args()['columns']==['5']
    page.locator('#media-browse-scope [value=general]').click()
    expect(page.locator('#media-browse-scope [value=general]')).to_be_disabled()
    assert args()['entry']==['video']
    page.locator('.channel-source-filter summary').click()
    page.locator('[data-source-shortcut][value=local]').click()
    expect(page.locator('.channel-source-filter summary')).to_have_text('本機')
    page.locator('.catalog-result-options summary').first.click()
    page.locator('[data-gallery-columns-option="4"]').click()
    page.get_by_text('設為此入口預設值', exact=True).click()
    expect(page.locator('.workspace-notice')).to_have_text('導覽列設定已儲存。')
    goto('music')
    assert args()['bookmark_group']==['music'] and args()['source']==['bookmarks']
    expect(page.locator('.channel-source-filter, .catalog-source-picker')).to_have_count(0)
    assert args()['view']==['grid']
    page.locator('#navigator-q').fill('music')
    page.locator('#navigator-q').press('Enter')
    page.wait_for_url('**/*q=music*')
    assert args()['bookmark_group']==['music'] and args()['q']==['music']
    assert args()['source']==['bookmarks'] and args()['mode']==['general']
    goto('video')
    assert args()['mode']==['general'] and args()['columns']==['4'] and args()['source']==['local']
    expect(page.locator('[data-gallery-view]')).to_have_attribute('data-gallery-columns','4')
    page.locator('#navigator-q').fill('video')
    page.locator('#navigator-q').press('Enter')
    page.wait_for_url('**/*q=video*')
    assert args()['entry']==['video'] and args()['q']==['video']
    page.reload()
    assert args()['columns']==['4']
    settings()
    task.locator('[data-edit=""]').click()
    editor=task.locator('#nav-editor')
    editor.locator('[name=name]').fill('設計收藏')
    editor.locator('[name=media]').select_option('image')
    editor.locator('[name=target]').select_option('local_folder:external:Design')
    editor.locator('[name=show_sort]').uncheck()
    editor.locator('#nav-save').click()
    expect(task.locator('#nav-rows strong').last).to_have_text('設計收藏')
    custom=task.locator('#nav-rows [data-key]').last.get_attribute('data-key')
    task.locator('#nav-rows [data-key]').last.drag_to(task.locator('#nav-rows [data-key]').first)
    expect(task.locator('#nav-rows strong').first).to_have_text('設計收藏')
    task.get_by_text('儲存順序', exact=True).click()
    expect(page.locator('.nav-links [data-entry]').first).to_have_text('設計收藏')
    goto(custom)
    assert args()['media']==['image'] and args()['target']==['local_folder:external:Design']
    expect(page.locator('[data-navigator-item]')).to_have_count(1)
    expect(page.locator('#navigator-sort')).to_have_count(0)
    settings()
    task.locator('[data-edit=album]').click()
    editor.locator('[name=show_mode]').check()
    editor.locator('#nav-save').click()
    expect(task.get_by_text('導覽列設定已儲存。')).to_be_visible()
    goto('album')
    expect(page.locator('#media-browse-scope')).to_be_visible()
    settings()
    task.locator(f'[data-edit="{custom}"]').click()
    page.once('dialog',lambda dialog:dialog.accept())
    editor.locator('[value=remove]').click()
    expect(task.locator('#nav-rows strong')).to_have_count(5)
    page.once('dialog',lambda dialog:dialog.accept())
    task.locator('#nav-order [value=restore]').click()
    page.wait_for_function("document.querySelector('.nav-links [data-entry=video]').href.includes('mode=nsfw')")
    expect(task.get_by_text('導覽列設定已儲存。')).to_be_visible()
    goto('video')
    assert args()['mode']==['nsfw'] and args()['columns']==['5']


def test_navigator_upgrade_keeps_progress_and_favorites(tmp_path):
    from alembic import command
    from sqlalchemy import create_engine
    from src.flowinone.resource_library.database import _alembic_config, sqlite_url

    path = tmp_path / 'before.db'
    config = _alembic_config(path)
    command.upgrade(config, '0045_bookmark_music_modes')
    engine = create_engine(sqlite_url(path))
    with engine.begin() as conn:
        conn.exec_driver_sql("""INSERT INTO catalog_items(id,identity_key,item_type,title,indexed_at,browse_mode)
            VALUES('clip','clip','video','Clip','now','non-h'),('song','song','web_page','Song','now','music')""")
        conn.exec_driver_sql("""INSERT INTO catalog_origins(id,catalog_item_id,source_kind,source_key,metadata_json,last_seen_at)
            VALUES('one','clip','eagle','a','{}','now'),('two','song','bookmarks','b','{"folder_path":"Music"}','now')""")
        conn.exec_driver_sql("INSERT INTO item_user_state(catalog_item_id,favorite,updated_at) VALUES('clip',1,'now')")
        conn.exec_driver_sql("""INSERT INTO catalog_reading_progress(item_id,kind,position,duration,observed_at,updated_at)
            VALUES('clip','video',34,100,1,'now')""")
        conn.exec_driver_sql('DELETE FROM catalog_browse_mode_dirty')
    command.upgrade(config, 'head')
    with engine.connect() as conn:
        assert dict(conn.exec_driver_sql('SELECT id,browse_mode FROM catalog_items').all()) == {
            'clip':'nsfw', 'song':'general'}
        assert conn.exec_driver_sql("""SELECT favorite,position,duration FROM item_user_state u
            JOIN catalog_reading_progress p ON p.item_id=u.catalog_item_id WHERE p.item_id='clip'""").one() == (1,34,100)
    engine.dispose()


def test_invalid_entry_and_folder_rules_do_not_overwrite_defaults(navigation):
    app,db,*_ = navigation
    client = app.test_client()
    page = BeautifulSoup(client.get('/library/navigation/').data,'html.parser')
    csrf = page.select_one('#nav-order [name=csrf_token]')['value']
    for form in [{'action':'add','name':'Bad','source':'unknown'},
                 {'action':'order','order':['music','music']},
                 {'action':'remove','key':'album'}]:
        response = client.post('/library/navigation/', data={**form,'csrf_token':csrf}, follow_redirects=True)
        result = BeautifulSoup(response.data,'html.parser')
        assert result.select_one('[role=alert]')
        assert len(result.select('#nav-rows [data-key]')) == 5
    saved = client.post('/library/modes/',data={'csrf_token':csrf,'bookmark_nsfw':'Design','bookmark_music':'Jazz'})
    assert saved.status_code == 302
    assert ModeService(db).folders()=={'nsfw':'Design','music':'Jazz'}
    page = BeautifulSoup(client.get('/home/').data,'html.parser')
    assert parse_qs(urlsplit(page.select_one('[data-entry=music]')['href']).query)['bookmark_group']==['Jazz']
    assert client.post('/library/modes/',data={'csrf_token':csrf,'bookmark_nsfw':'','bookmark_music':'x'}).status_code == 400
    assert ModeService(db).folders()=={'nsfw':'Design','music':'Jazz'}
