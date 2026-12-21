"""Offline desktop journeys through real Eagle album relationships and home choices."""
import json
import os
from pathlib import Path
from threading import Thread
from urllib.parse import parse_qs, urlencode, urlsplit

import pytest
from sqlalchemy import text
from werkzeug.serving import make_server

from test_eagle_albums import albums, TITLE
from src.flowinone.catalog.classification import ClassificationService
from src.flowinone.catalog.modes import ModeService


@pytest.fixture
def desktop_home(albums):
    app,_,db,sync,catalog,source,folders,items,signature,_=albums
    for book in range(3):
        folder=f'home-book-{book}'
        folders[folder]={'name':f'Portrait book {book}','parent_id':'parent','description':''}
        for page in range(1,4):
            items.append({'id':f'{folder}-page-{page}','name':f'{page}.jpg','media_type':'image',
                          'ext':'jpg','folders':[folder],'tags':['nature'],
                          'thumbnail_route':'/static/collection_nsfw.svg','modified_at':'1'})
    for index in range(3):
        items.append({'id':f'home-video-{index}','name':f'Nature clip {index}','media_type':'video',
                      'ext':'mp4','folders':['videos'],'tags':['nature'],
                      'thumbnail_route':'/static/collection_nsfw.svg','modified_at':'1'})
    # Distinct groups exercise a populated discovery grid, not only the
    # intentionally deduplicated small-library/empty-shelf state.
    for topic in ('architecture','travel','landscape','street','ceramics','portrait light',
                  'forest','ocean','night scenes','studio sketches'):
        for index in range(3):
            items.append({'id':f'home-{topic}-{index}','name':f'{topic.title()} clip {index}',
                          'media_type':'video','ext':'mp4','folders':['videos'],'tags':[topic],
                          'thumbnail_route':'/static/collection_nsfw.svg','modified_at':'1'})
    sync.sync(['eagle'])
    ModeService(db).set_library_mode(signature,'nsfw')
    with db.engine.connect() as conn:
        books=conn.execute(text("SELECT id FROM catalog_items WHERE item_type='album'")).scalars().all()
    for item in books:
        ClassificationService(db).replace_tags(item,['nature'])
        ClassificationService(db).update(item,{'people':['Artist A'],'topics':['Portrait']})
    with db.write_transaction() as conn:
        for mode,kind,source,label in [('music','web_page','bookmarks','Ambient'),('general','web_page','resources','Learning')]:
            for index in range(3):
                sync._upsert(conn,identity_key=f'{mode}-{index}',source_kind=source,source_key=f'{mode}-{index}',
                    item_type=kind,title=f'{label} collection {index}',tags=[(label,source)],
                    metadata={'folder_path':'Music'} if mode == 'music' else {'browse_mode':mode},
                    thumbnail_ref='/static/collection_general.svg',
                    detail_uri='https://example.test/'+mode+str(index))
    return app,db


@pytest.mark.parametrize('width',[1280,1440])
@pytest.mark.parametrize('ui',['baseline','workbench'])
def test_home_organization_album_return_and_three_modes(desktop_home,width,ui):
    from playwright.sync_api import sync_playwright, expect
    app,db=desktop_home
    server=make_server('127.0.0.1',0,app,threaded=True)
    thread=Thread(target=server.serve_forever,daemon=True);thread.start()
    base=f'http://127.0.0.1:{server.server_port}'
    review=Path(os.environ['FLOWINONE_REVIEW_DIR']) if os.environ.get('FLOWINONE_REVIEW_DIR') else None
    if review: review.mkdir(parents=True,exist_ok=True)
    try:
        with sync_playwright() as p:
            browser=p.chromium.launch(channel='chrome',headless=True)
            context=browser.new_context(viewport={'width':width,'height':900})
            page=context.new_page();errors=[]
            page.on('pageerror',lambda error:errors.append(str(error)))
            page.goto(base+'/home/nsfw/?source=eagle&ui='+ui,wait_until='networkidle')
            assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
            assert page.locator('.gallery-card').count()==0
            assert page.locator('#global-source-form').count()==1
            if review: page.screenshot(path=str(review/f'discovery-home-{ui}-{width}.png'),full_page=True)
            first=page.locator('[data-collection]').filter(has_text='nature').first
            key=first.get_attribute('data-collection')
            card=first.locator('xpath=..')
            card.locator('summary').press('Enter')
            with page.expect_navigation(wait_until='networkidle'):
                card.get_by_role('button',name='置頂於首頁',exact=True).click()
            assert page.locator('.home-featured-grid [data-collection]').first.get_attribute('data-collection')==key
            previous=set(page.locator('.home-featured-grid [data-collection]').evaluate_all('(links)=>links.map(link=>link.dataset.collection)'))
            with page.expect_navigation(wait_until='networkidle'):
                page.get_by_role('link',name='換一批',exact=True).click()
            assert page.locator('.home-featured-grid [data-collection]').first.get_attribute('data-collection')==key
            assert previous!=set(page.locator('.home-featured-grid [data-collection]').evaluate_all('(links)=>links.map(link=>link.dataset.collection)'))
            pinned=page.locator(f'[data-collection="{key}"]').locator('xpath=..')
            pinned.locator('summary').click()
            with page.expect_navigation(wait_until='networkidle'):
                pinned.get_by_role('link',name='選擇封面與調整順序').click()
            radio=page.locator('.home-cover-picker input').first
            cover=radio.get_attribute('value');radio.check()
            page.locator('input[name="sort_order"]').fill('2')
            with page.expect_navigation(wait_until='networkidle'):
                page.locator('#home-options-form').get_by_role('button',name='儲存首頁設定',exact=True).click()
            assert page.locator(f'input[name="cover_item_id"][value="{cover}"]').is_checked()
            if review: page.screenshot(path=str(review/f'discovery-options-{ui}-{width}.png'),full_page=True)
            with page.expect_navigation(wait_until='networkidle'):
                page.get_by_role('button',name='保存為智慧 Collection',exact=True).click()
            saved_key=urlsplit(page.url).path.split('/')[-3]
            assert saved_key.startswith('custom-')
            page.locator('#collection-label').fill('Saved nature topic')
            with page.expect_navigation(wait_until='networkidle'):
                page.locator('button[name="action"][value="save"]').click()
            page.goto(base+'/home/nsfw/?source=eagle&ui='+ui,wait_until='networkidle')
            saved=page.locator(f'[data-collection="{saved_key}"]').locator('xpath=..')
            saved.locator('summary').click()
            with page.expect_navigation(wait_until='networkidle'):
                saved.get_by_role('button',name='不再推薦這個集合',exact=True).click()
            assert page.locator(f'[data-collection="{saved_key}"]').count()==0
            page.get_by_role('link',name='首頁集合整理與恢復').click()
            row=page.locator('.home-preference-list li').filter(has_text='Saved nature topic')
            with page.expect_navigation(wait_until='networkidle'):
                row.get_by_role('button',name='恢復到首頁',exact=True).click()
            page.goto(base+'/home/nsfw/?source=eagle&ui='+ui,wait_until='networkidle')
            page.locator(f'[data-collection="{saved_key}"]').click()
            payload=json.loads(page.locator('[data-navigator-query-payload]').get_attribute('data-navigator-query-payload'))
            assert payload['presentation']=='works' and payload['mode']=='nsfw' and payload['sources']==['eagle']
            assert page.locator('.collection-type-tabs').is_visible()
            page.locator('.collection-type-tabs').get_by_role('link',name='漫畫／圖集',exact=True).click()
            page.wait_for_url(lambda url: parse_qs(urlsplit(url).query).get('media') == ['album'])
            assert parse_qs(urlsplit(page.url).query)['media']==['album']
            page.get_by_role('link',name='開啟圖集 '+TITLE,exact=True).click()
            assert parse_qs(urlsplit(page.url).query)['sort']==['page_order']
            album_target = parse_qs(urlsplit(page.url).query)['target']
            expect(page.get_by_role('heading', name=TITLE, exact=True)).to_be_visible()
            assert page.locator('[data-navigator-item] h3').first.inner_text()=='1.jpg'
            expect(page.locator('.navigator-advanced, #album-filter-query')).to_have_count(0)
            page.locator('[data-album-return]').click()
            assert parse_qs(urlsplit(page.url).query)['target'] == ['collection:' + saved_key]
            page.get_by_role('link', name='開啟圖集 '+TITLE, exact=True).click()
            page.locator('#globalSearch').fill('Portrait book 0')
            page.locator('#globalSearch').press('Enter')
            expect(page.get_by_role('link', name='開啟圖集 Portrait book 0', exact=True)).to_be_visible()
            collection_search = parse_qs(urlsplit(page.url).query)
            assert collection_search['channel'] == ['album'] and collection_search['mode'] == ['nsfw']
            assert collection_search['source'] == ['eagle']
            assert not {'target', 'album_reading', 'return_to', 'presentation', 'tags'} & collection_search.keys()
            for channel in ('', 'album'):
                params = {'mode': 'nsfw', 'source': 'eagle', 'q': TITLE, 'ui': ui}
                if channel:
                    params['channel'] = channel
                page.goto(base+'/navigator/?'+urlencode(params), wait_until='networkidle')
                cover = page.get_by_role('link', name='開啟圖集 '+TITLE, exact=True)
                cover.focus()
                cover.press('Enter')
                reader_params = parse_qs(urlsplit(page.url).query)
                assert reader_params['album_reading'] == ['1'] and reader_params['target'] == album_target
                expect(page.get_by_role('heading', name=TITLE, exact=True)).to_be_visible()
                search = page.locator('#globalSearch')
                expect(search).to_have_value('')
                if review:
                    page.screenshot(path=str(review/f'album-search-{channel or "mixed"}-{ui}-{width}.png'))
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
                page.locator('[data-album-return]').click()
                assert parse_qs(urlsplit(page.url).query)['q'] == [TITLE]
                expect(cover).to_be_in_viewport()
                cover.click()
                search.fill('另一章')
                search.press('Enter')
                expect(page.locator('[data-navigator-item] h3').filter(has_text='另一章')).to_have_count(1)
                result_params = parse_qs(urlsplit(page.url).query)
                assert result_params['channel'] == ['album']
                assert 'album_reading' not in result_params and 'target' not in result_params
            page.goto(base+'/home/nsfw/?source=eagle&ui='+ui, wait_until='networkidle')
            # Source and UI persist; the other modes never reuse NSFW entries.
            page.locator('[data-global-source-all]').click()
            with page.expect_navigation(wait_until='networkidle'):
                page.get_by_role('button',name='Apply／套用來源',exact=True).click()
            for mode,label in [('music','Ambient'),('general','Learning')]:
                if mode == 'music':
                    # Legacy discovery links remain readable, but Music now has its own shortcut.
                    expect(page.locator('#browse-mode [value=music]')).to_have_count(0)
                    page.goto(page.url.replace('/home/nsfw/', '/home/music/'), wait_until='networkidle')
                else:
                    with page.expect_navigation(wait_until='networkidle'):
                        page.locator('#browse-mode').select_option(mode)
                assert page.locator('html').get_attribute('data-ui')==ui
                assert page.locator('body').get_attribute('data-browse-mode')==mode
                assert set(parse_qs(urlsplit(page.url).query)['source']) == {'local', 'eagle', 'bookmarks', 'resources'}
                assert page.locator(f'[data-collection="{saved_key}"]').count()==0
                assert label.casefold() in page.locator('#main-content').inner_text().casefold()
                assert page.locator('[data-home-refresh-unavailable]').is_visible()
                assert not page.locator('[data-home-refresh]').count()
                assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
                if review: page.screenshot(path=str(review/f'discovery-home-{mode}-{ui}-{width}.png'),full_page=True)
                page.locator('.home-directory-link').click()
                assert urlsplit(page.url).path==f'/home/{mode}/collections/'
                assert page.locator('body').get_attribute('data-browse-mode')==mode
                assert set(parse_qs(urlsplit(page.url).query)['source']) == {'local', 'eagle', 'bookmarks', 'resources'}
                # Wait for the mode selector's change handler before the next selection.
                with page.expect_navigation(wait_until='networkidle'):
                    page.get_by_role('link', name='回到推薦首頁').click()
                assert urlsplit(page.url).path == f'/home/{mode}/'
                assert page.locator('#browse-mode').input_value() == mode
            assert not errors
            browser.close()
    finally:
        server.shutdown();thread.join(timeout=3)


@pytest.mark.parametrize('width', [1280, 1440])
def test_home_layouts_persist_and_follow_sources(desktop_home, width):
    from playwright.sync_api import sync_playwright, expect

    app, _ = desktop_home
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f'http://127.0.0.1:{server.server_port}'
    home = base + '/home/nsfw/?source=eagle&ui=workbench'
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(channel='chrome')
            page = browser.new_page(viewport={'width': width, 'height': 900})
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.goto(home)
            layout = page.get_by_label('切換首頁版面')
            expect(layout).to_have_value('native')
            expect(page.locator('.tile.t0').first).to_be_visible()
            expect(page.locator('.tile.t1').first).to_be_visible()
            expect(page.locator('.tile.t2').first).to_be_visible()
            for link in page.locator('.shelf .row a').all():
                params = parse_qs(urlsplit(link.get_attribute('href')).query)
                assert params['source'] == ['eagle'] and params['ui'] == ['workbench']
            topics = page.locator('.tile.t0 a')
            initial = topics.evaluate_all('links => links.map(link => link.href)')
            page.reload()
            expect(page.locator('.tile.t0').first).to_be_visible()
            assert topics.evaluate_all('links => links.map(link => link.href)') == initial
            page.locator('[data-mix="0"]').click()
            rotated = topics.evaluate_all('links => links.map(link => link.href)')
            assert rotated != initial
            page.reload()
            expect(page.locator('.tile.t0').first).to_be_visible()
            assert topics.evaluate_all('links => links.map(link => link.href)') == rotated
            layout.select_option('youtube')
            expect(page.locator('aside')).to_have_count(1)
            expect(page.locator('.app-nav input[type=search]')).to_have_count(1)
            page.get_by_role('group', name='本頁內容類型').get_by_role('button', name='漫畫／圖集').click()
            expect(page.locator('.tile.t1')).to_have_count(0)
            expect(page.locator('.tile.t2').first).to_be_visible()
            layout.select_option('giga')
            grid = page.locator('#feed .grid')
            assert grid.evaluate('el => getComputedStyle(el).gridTemplateColumns.split(" ").length') == 5
            page.get_by_label('搜尋本頁主題與作品').fill('Nature clip')
            expect(grid.locator('.tile')).to_have_count(3)
            layout.select_option('pin')
            expect(page.locator('.wall-col')).to_have_count(6)
            page.locator('.wall .tile').first.hover()
            page.locator('.wall .save').first.click()
            page.get_by_role('button', name='本頁暫存').click()
            expect(page.locator('.wall .tile')).to_have_count(1)
            page.locator('.wall .tile a').click()
            expect(page.locator('dialog[open]')).to_be_visible()
            page.keyboard.press('Escape')
            page.goto(base + '/home/music/')
            expect(layout).to_have_count(0)
            page.goto(home)
            expect(layout).to_have_value('pin')
            expect(page.locator('.wall-col')).to_have_count(6)
            page.get_by_role('link', name='整理主題', exact=True).click()
            expect(page.locator('#global-source-form')).to_be_in_viewport()
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            assert not errors
            browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=3)


@pytest.mark.parametrize('width', [1280, 1440])
def test_daily_eagle_desktop(desktop_home, width):
    from playwright.sync_api import sync_playwright, expect
    app, _ = desktop_home
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with sync_playwright() as p:
            browser = p.chromium.launch(channel='chrome', headless=True)
            page = browser.new_page(viewport={'width': width, 'height': 900})
            page.goto(f'http://127.0.0.1:{server.server_port}/navigator/?source=eagle&mode=nsfw&channel=video')
            sort = page.locator('[data-catalog-sort]')
            assert sort.input_value() == 'daily'
            cards = page.locator('[data-navigator-item]')
            def order():
                return cards.evaluate_all('nodes => nodes.map(node => node.dataset.navigatorItem)')
            first = order()
            assert len(first) >= 30
            page.reload()
            assert order() == first
            shuffle = page.locator('[data-catalog-reshuffle]').first
            if not shuffle.is_visible():
                page.locator('.catalog-result-options > summary').click()
            shuffle.click()
            page.wait_for_url('**/*seed=*')
            page.wait_for_load_state('networkidle')
            shuffled = order()
            assert shuffled != first and sorted(shuffled) == sorted(first)
            expect(sort).to_have_value('daily')
            page.reload()
            assert order() == shuffled
            page.go_back(wait_until='networkidle')
            assert order() == first
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            browser.close()
    finally:
        server.shutdown()
        thread.join()
