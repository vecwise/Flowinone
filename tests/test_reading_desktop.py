"""Desktop album continuation and real HTML video seek/pause persistence."""
import os
from pathlib import Path
import subprocess
from threading import Thread
from urllib.parse import urlencode
import pytest
from werkzeug.serving import make_server
from playwright.sync_api import sync_playwright,expect
from test_eagle_albums import albums
from test_reading_progress import book_data


@pytest.mark.parametrize('width',[1280,1440])
@pytest.mark.parametrize('ui',['baseline','workbench'])
def test_resume_later_album_page_next_book_and_video_time(albums,tmp_path,monkeypatch,width,ui):
    app,_,db,reading,query,book,pages=book_data(albums)
    from dataclasses import replace
    query=replace(query,reverse=True)
    reading.save(book,query,member_id=pages[79]['id'],context=query)
    clip=tmp_path/'continuation.mp4'
    subprocess.run(['ffmpeg','-loglevel','error','-f','lavfi','-i','color=c=blue:s=64x64:r=5',
                    '-t','20','-c:v','libx264','-pix_fmt','yuv420p',str(clip)],check=True)
    app.config['FLOWINONE_MEDIA_ROOTS']=[str(tmp_path)]
    from types import SimpleNamespace
    monkeypatch.setattr('src.flowinone.catalog.api.get_eagle_image_details',lambda _: (
        {},SimpleNamespace(source_url='/static/default_thumbnail.svg')))
    monkeypatch.setattr('src.flowinone.web.eagle.get_eagle_video_details',lambda _: (
        {'name':'Continuation test clip','fileName':'continuation.mp4','ext':'mp4'},
        {'source_url':'/serve_video/'+str(clip).lstrip('/'),'mime_type':'video/mp4'}))
    from sqlalchemy import text
    with db.engine.connect() as conn:
        video=conn.execute(text("SELECT catalog_item_id FROM catalog_origins WHERE source_key='video'")).scalar()
    reading.save(video,query,position=8,duration=20,context=query)
    server=make_server('127.0.0.1',0,app,threaded=True)
    thread=Thread(target=server.serve_forever,daemon=True);thread.start()
    base=f'http://127.0.0.1:{server.server_port}'
    review=Path(os.environ['FLOWINONE_REVIEW_DIR']) if os.environ.get('FLOWINONE_REVIEW_DIR') else None
    if review:review.mkdir(parents=True,exist_ok=True)
    try:
        with sync_playwright() as p:
            browser=p.chromium.launch(channel='chrome',headless=True)
            context=browser.new_context(viewport={'width':width,'height':900})
            context.add_cookies([{'name':'flowinone_browse_sources','value':'eagle','url':base},
                                 {'name':'flowinone_browse_mode','value':'non-h','url':base}])
            page=context.new_page();errors=[]
            page.on('pageerror',lambda error:errors.append(str(error)))
            page.goto(base+f'/catalog/items/{book}/resume/?ui='+ui,wait_until='networkidle')
            expect(page.locator(f'#item-{pages[79]["id"]}')).to_be_in_viewport()
            expect(page.locator('[data-album-reader]')).not_to_be_in_viewport()
            page.locator('[data-reading-complete]').scroll_into_view_if_needed()
            page.locator('[data-reading-complete]').click()
            expect(page.locator('[data-reading-status]')).to_have_text('已讀完')
            assert page.locator('[data-reading-next]').count()==1
            # One-page search captures the actual reader controls without a 30k-pixel book screenshot.
            from urllib.parse import urlsplit,parse_qsl
            current=urlsplit(page.url)
            pairs=[(k,v) for k,v in parse_qsl(current.query) if k not in {'cursor','q','resume_page'}]+[('q','80.jpg')]
            page.goto(base+current.path+'?'+urlencode(pairs),wait_until='networkidle')
            if review:page.screenshot(path=str(review/f'reading-{ui}-{width}.png'),full_page=True)
            with page.expect_navigation(wait_until='networkidle'):
                page.locator('[data-reading-next]').click()
            assert 'collection%3Anon-h-all' in page.locator('[data-album-return]').get_attribute('href')
            page.goto(base+'/EAGLE_video/video/?'+urlencode({'ui':ui,'return_to':'/navigator/?'+urlencode({'target':'collection:non-h-all','mode':'non-h','source':'eagle'})}),wait_until='networkidle')
            player=page.locator('.media-reading-stage video')
            page.wait_for_function('document.querySelector(".media-reading-stage video").currentTime>=7.9')
            player.evaluate('(video)=>video.play()')
            player.evaluate('(video)=>{video.currentTime=12;video.pause()}')
            expect(page.locator('[data-reading-status]')).to_contain_text('已保存 0:12')
            page.reload(wait_until='networkidle')
            page.wait_for_function('document.querySelector(".media-reading-stage video").currentTime>=11.9')
            page.wait_for_function('(()=>{const v=document.querySelector(".media-reading-stage video");return !v.seeking && v.readyState>=3})()')
            # Exercise the resumed playback, then capture a decoded, paused frame.
            player.evaluate('(video)=>video.play()')
            page.wait_for_function('document.querySelector(".media-reading-stage video").currentTime>=12.4')
            player.evaluate('(video)=>video.pause()')
            expect(page.locator('[data-reading-status]')).to_contain_text('已保存 0:12')
            assert page.locator('html').get_attribute('data-ui')==ui
            assert page.evaluate('document.documentElement.scrollWidth<=innerWidth')
            if review:page.screenshot(path=str(review/f'video-resume-{ui}-{width}.png'),full_page=True)
            assert not errors
            browser.close()
    finally:
        server.shutdown();thread.join(timeout=3)
