"""Preview, apply, find, reject ambiguity, and undo names on desktop."""
import os
from pathlib import Path
from threading import Thread
import pytest
from playwright.sync_api import sync_playwright,expect
from werkzeug.serving import make_server
from test_home_discovery_engine import discovery_library


@pytest.mark.parametrize('width',[1280,1440])
@pytest.mark.parametrize('ui',['baseline','workbench'])
def test_alias_organization_preserves_scope_and_supports_undo(discovery_library,width,ui):
    app,_,db,ids=discovery_library
    import json,time
    from sqlalchemy import text
    from src.flowinone.catalog.query import CatalogQuery
    from src.flowinone.resource_library.models import utc_now_text
    with db.write_transaction() as conn:
        for index in range(6):
            conn.execute(text('''INSERT INTO catalog_reading_progress
                (item_id,kind,position,duration,completed,context_json,observed_at,updated_at)
                VALUES(:id,:kind,10,100,0,:context,:observed,:now)'''),
                {'id':ids[f'eagle-{index}'],'kind':'album' if index<3 else 'video',
                 'context':json.dumps(CatalogQuery.create(mode='nsfw',sources=['eagle']).public_dict()),
                 'observed':int(time.time()*1000),'now':utc_now_text()})
    server=make_server('127.0.0.1',0,app,threaded=True)
    thread=Thread(target=server.serve_forever,daemon=True);thread.start()
    base=f'http://127.0.0.1:{server.server_port}'
    review=Path(os.environ['FLOWINONE_REVIEW_DIR']) if os.environ.get('FLOWINONE_REVIEW_DIR') else None
    if review:review.mkdir(parents=True,exist_ok=True)
    try:
        with sync_playwright() as p:
            browser=p.chromium.launch(channel='chrome',headless=True)
            context=browser.new_context(viewport={'width':width,'height':900})
            page=context.new_page();errors=[]
            page.on('pageerror',lambda error:errors.append(str(error)))
            page.goto(base+'/library/classification/?mode=nsfw&source=eagle&ui='+ui,wait_until='networkidle')
            form=page.locator('[data-alias-form]')
            form.locator('[name=alias_name]').fill('studio');form.locator('[name=canonical_name]').fill('nature')
            with page.expect_navigation(wait_until='networkidle'):
                form.get_by_role('button',name='預覽目前範圍',exact=True).click()
            expect(page.locator('.alias-preview')).to_contain_text('合併後 6 筆作品')
            assert page.locator('table caption',has_text='目前名稱對應').count()==0
            if review:
                page.locator('h1').click()
                page.evaluate('window.scrollTo(0,0)')
                page.screenshot(path=str(review/f'aliases-preview-{ui}-{width}.png'),full_page=True)
            with page.expect_navigation(wait_until='networkidle'):
                page.get_by_role('button',name='儲存名稱對應',exact=True).click()
            form=page.locator('[data-alias-form]')
            form.locator('[name=alias_kind]').select_option('people')
            form.locator('[name=alias_name]').fill('Artist A');form.locator('[name=canonical_name]').fill('Painter')
            with page.expect_navigation(wait_until='networkidle'):
                form.get_by_role('button',name='儲存名稱對應',exact=True).click()
            form=page.locator('[data-alias-form]')
            form.locator('[name=alias_kind]').select_option('people')
            form.locator('[name=alias_name]').fill('Artist A');form.locator('[name=canonical_name]').fill('Another')
            with page.expect_navigation(wait_until='networkidle'):
                form.get_by_role('button',name='儲存名稱對應',exact=True).click()
            expect(page.locator('[role=alert]')).to_contain_text('已有不同對應')
            assert page.locator('[name=canonical_name]').input_value()=='Another'
            page.goto(base+'/home/nsfw/?q=Artist%20A&ui='+ui,wait_until='networkidle')
            assert page.locator('[data-collection]').filter(has_text='Painter').count()==1
            assert page.locator('#browse-mode').input_value()=='nsfw'
            assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
            if review:page.screenshot(path=str(review/f'aliases-home-{ui}-{width}.png'),full_page=True)
            # Populate distinct, overlapping subjects as a synthetic discovery library.
            from src.flowinone.catalog.classification import ClassificationService
            groups={'Forest':{0,1,3},'Travel':{0,2,4},'Architecture':{1,2,5},'Night':{3,4,5}}
            for index in range(6):
                ClassificationService(db).update(ids[f'eagle-{index}'],{
                    'topics':[name for name,members in groups.items() if index in members]})
            page.goto(base+'/home/nsfw/?ui='+ui,wait_until='networkidle')
            continuing = page.locator('[aria-labelledby=home-reading] a')
            assert continuing.count() == 6
            expect(continuing.first.locator('strong')).to_have_css('font-weight', '400')
            expect(page.locator('.home-collection h3').first).to_have_css('font-weight', '400')
            headings=page.locator('main h2').all_text_contents()
            assert headings.index('這次的精選')<headings.index('沿著主題繼續逛')<headings.index('從上次看到的地方繼續')
            assert page.locator('#home-featured').is_visible()
            assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
            if review:page.screenshot(path=str(review/f'continuation-home-{ui}-{width}.png'),full_page=True)
            page.goto(base+'/library/classification/?mode=nsfw&source=eagle&ui='+ui,wait_until='networkidle')
            with page.expect_navigation(wait_until='networkidle'):
                page.get_by_role('button',name='移除 Artist A 的名稱對應',exact=True).click()
            assert page.get_by_role('button',name='移除 Artist A 的名稱對應',exact=True).count()==0
            assert page.get_by_role('button',name='移除 studio 的名稱對應',exact=True).count()==1
            assert page.locator('html').get_attribute('data-ui')==ui
            assert not errors
            browser.close()
    finally:
        server.shutdown();thread.join(timeout=3)
