"""Exercise the shared frame against isolated Catalog, bookmark and folder data."""
import os
from pathlib import Path
from threading import Thread
from urllib.parse import urlsplit

import pytest
from playwright.sync_api import expect, sync_playwright
from werkzeug.serving import make_server

from src.flowinone.catalog.sync import CatalogSyncService
from test_workbench_navigation import navigation
from card_menu_checks import check_card_menu


@pytest.fixture(params=[1280, 1440])
def desktop(navigation, request, monkeypatch, tmp_path):
    monkeypatch.setattr('src.flowinone.config.CHROME_BOOKMARK_PATH', '/demo/Chrome/Bookmarks')
    monkeypatch.setattr('src.flowinone.web.local.DB_route_external', '/demo/Photos')
    monkeypatch.setattr('src.flowinone.web.local.DB_route_internal', '/demo/Library')
    app, db, *_ = navigation
    bookmarks = tmp_path / 'Bookmarks'
    bookmarks.write_text('{"roots":{"bookmark_bar":{"type":"folder","name":"Demo","children":['
                         '{"type":"url","name":"Chrome article","url":"https://example.test/chrome"}]}}}')
    app.config['CHROME_BOOKMARK_PATH'] = str(bookmarks)
    sync = CatalogSyncService(db)
    covers = ['collection_general', 'collection_music', 'collection_career', 'default_video_thumbnail']
    with db.write_transaction() as conn:
        for index in range(16):
            for kind in ('album', 'video'):
                key = f'{kind}-{index}'
                sync._upsert(conn, identity_key=key, source_kind='local', source_key=key,
                             item_type=kind, title=key,
                             thumbnail_ref=f'/static/{covers[index % 4]}.svg')
    server = make_server('127.0.0.1', 0, app, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    errors = []
    try:
        with sync_playwright() as runtime:
            browser = runtime.chromium.launch(channel='chrome')
            page = browser.new_page(base_url=f'http://127.0.0.1:{server.server_port}',
                                    viewport={'width': request.param, 'height': 900})
            page.set_default_timeout(6000)
            page.on('pageerror', lambda error: errors.append(str(error)))
            yield page, request.param
            browser.close()
            assert not errors
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def frame(page):
    expect(page.locator('.app-nav')).to_have_count(1)
    expect(page.locator('.nav-links a')).to_have_text(['首頁', '我的收藏', 'General', 'Music', '影片', '漫畫／圖集'])
    expect(page.locator('#app-sidebar')).to_have_count(1)
    gear = page.get_by_role('link', name='設定與管理', exact=True)
    assert urlsplit(gear.get_attribute('href')).path == '/library/'
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    assert gear.bounding_box()['x'] > page.viewport_size['width'] - 80


def capture(page, width, name):
    if folder := os.getenv('FLOWINONE_REVIEW_DIR'):
        Path(folder).mkdir(parents=True, exist_ok=True)
        page.screenshot(path=Path(folder) / f'{name}-{width}.png')


def test_navigation_sidebar_and_management(desktop):
    page, width = desktop
    toggle = page.locator('#sidebar-toggle')
    side = page.locator('#app-sidebar')
    for path in ['/home/', '/home/nsfw/', '/home/music/', '/home/collections/',
                 '/EAGLE_folders/', '/chrome/bookmark_bar/', '/folders/']:
        assert page.goto(path).ok
        frame(page)
        if side.is_visible():
            toggle.click()
        expect(side).to_be_hidden()
        toggle.click()
        expect(side.locator('[data-workbench-range=all]')).to_be_visible()
        frame(page)
        page.keyboard.press('Control+b')
        expect(side).to_be_hidden()

    before = page.url
    page.locator('.app-settings').click()
    expect(page.get_by_role('dialog', name='設定與管理')).to_be_visible()
    page.keyboard.press('Escape')
    assert page.url == before
    # The standalone management URL remains available for bookmarks.
    page.goto(page.locator('.app-settings').get_attribute('href'))
    expect(side.locator('.mode-tabs')).to_be_visible()
    assert urlsplit(page.url).path == '/library/'
    assert page.evaluate('getComputedStyle(document.body).colorScheme') == 'light'
    capture(page, width, 'management')
    side.locator('[data-side-tab=library]').click()
    side.locator('#workbench-folder-search').fill('Eagle Parent')
    parent = side.locator('[data-folder-key$=":parent"] a').first
    expect(parent).to_be_visible()
    expect(parent).to_have_attribute('title', 'Eagle Parent')
    parent.click(button='right')
    page.get_by_role('button', name='釘選資料夾', exact=True).click()
    expect(side.locator('[data-shortcuts] a')).to_have_count(1)
    side.locator('[data-side-tab=manage]').click()
    expect(page.locator('#browse-mode-form, #media-browse-scope')).to_have_count(0)
    names = side.locator('.mode-tabs a').all_text_contents()
    assert {'導覽列設定', '來源分類規則', '頁面測試', '收藏總覽', '偏好管理'} <= set(names)
    for name in names:
        side.get_by_role('link', name=name, exact=True).click()
        if name == 'Eagle 管理':
            assert urlsplit(page.url).path == '/EAGLE_folders/'
            expect(page.locator('#browse-mode-form')).to_have_count(0)
            page.goto(page.locator('.app-settings').get_attribute('href'))
            continue
        expect(side.locator('.mode-tabs [aria-current]')).to_have_text(name)
        assert page.evaluate('getComputedStyle(document.body).colorScheme') == 'light'
        expect(page.locator('#browse-mode-form, #media-browse-scope')).to_have_count(0)
        if name == '頁面測試':
            assert urlsplit(page.url).path == '/route-guide/'
        frame(page)
    toggle.click()
    expect(side).to_be_hidden()

    page.goto('/navigator/?ui=workbench&mode=general')
    toggle.click()
    side.locator('[data-shortcuts] a').first.click()
    page.wait_for_url('**/*target=*')
    expect(side.locator('[data-folder-key$=":parent"] a[aria-current]')).to_be_visible()
    capture(page, width, 'folders')
    grip = page.locator('#side-resize')
    grip.press('ArrowRight')
    expect(grip).to_have_attribute('aria-valuenow', '248')
    page.reload()
    assert side.bounding_box()['width'] == 248
    grip.hover()
    page.mouse.down()
    page.mouse.move(310, 360)
    page.mouse.up()
    assert side.bounding_box()['width'] == 310
    grip.dblclick()
    assert side.bounding_box()['width'] == 240
    side.locator('[data-side-pin]').click()
    expect(page.locator('#sidebar-shade')).to_be_visible()
    page.keyboard.press('Escape')
    expect(side).to_be_hidden()
    toggle.click()
    page.mouse.click(width - 40, 450)
    expect(side).to_be_hidden()


@pytest.mark.parametrize('query', ['scope=all', 'channel=album', 'channel=video'])
def test_first_toggle_reflows_cards_without_losing_search(desktop, query):
    page, width = desktop
    page.goto('/navigator/?mode=general&' + query)
    grid = page.locator('[data-gallery-view]')
    draft = page.locator('#navigator-q')
    draft.fill('draft')
    closed = 5 if width == 1280 or query == 'channel=video' else 6
    toggle = page.locator('#sidebar-toggle')
    for step, columns in enumerate([closed, 4 if width == 1280 else 5, closed]):
        if step:
            toggle.click()
        expect(grid).to_have_attribute('data-gallery-columns', str(columns))
        expect(draft).to_have_value('draft')
        frame(page)
        page.wait_for_function("""columns => {
            const cards = [...document.querySelectorAll('[data-gallery-view] > [data-navigator-item]')]
                .map(card => card.getBoundingClientRect());
            if (cards.length < 12 || new Set(cards.map(c => Math.round(c.x))).size !== columns) return false;
            return cards.every((c, i) => c.height > 60 && cards.slice(i+1).every(b =>
                c.right <= b.left+1 || b.right <= c.left+1 || c.bottom <= b.top+1 || b.bottom <= c.top+1));
        }""", arg=columns)
        if step == 1 and query == 'scope=all':
            capture(page, width, 'collection')
    if query == 'scope=all':
        page.evaluate('window.scrollTo(0, 480)')
        card = grid.evaluate_handle(
            'grid => [...grid.children].find(c => c.getBoundingClientRect().bottom > 70)')
        before = card.evaluate('c => c.getBoundingClientRect().top')
        # Locator.click scrolls the sticky button into view before dispatching.
        button = toggle.bounding_box()
        page.mouse.click(button['x'] + 12, button['y'] + 12)
        expect(toggle).to_have_attribute('aria-expanded', 'true')
        page.wait_for_function('(args) => Math.abs(args.card.getBoundingClientRect().top - args.before) < 3',
                               arg={'card': card, 'before': before})
    else:
        page.locator('.catalog-result-options > summary').click()
        page.locator('[data-gallery-columns-option="7"]').click()
        toggle.click()
        expect(grid).to_have_attribute('data-gallery-columns', '7')
        expect(draft).to_have_value('draft')


def test_mixed_info_list_has_uniform_thumbnail_rows(desktop):
    page, width = desktop
    page.goto('/navigator/?mode=general&sort=title&limit=60')
    page.get_by_role('button', name='資訊清單').click()
    grid = page.locator('[data-gallery-view="list"]')
    rows = grid.locator('.gallery-card').evaluate_all("""cards => cards.map(card => {
        const box = selector => card.querySelector(selector).getBoundingClientRect();
        const thumb = box('.gallery-card-media');
        const title = box('h3');
        return {kind: card.dataset.mediaCategory, top: card.getBoundingClientRect().top,
                bottom: card.getBoundingClientRect().bottom, x: thumb.x,
                size: [thumb.width, thumb.height], titleBeside: title.width > 0 && title.x >= thumb.right};
    })""")
    assert {row['kind'] for row in rows} >= {'page', 'image', 'video', 'album'}
    assert {tuple(row['size']) for row in rows} == {(112, 68)}
    assert len({row['x'] for row in rows}) == 1
    expect(grid.locator("[data-media-src][src]")).to_have_count(0)
    assert all(row['titleBeside'] for row in rows)
    assert all(a['bottom'] <= b['top'] for a, b in zip(rows, rows[1:]))
    expect(grid.locator('[data-continuous-media]:visible')).to_have_count(0)
    frame(page)
    capture(page, width, 'mixed-list')


def test_bookmark_list_shows_title_without_thumbnail(desktop):
    page, width = desktop
    page.goto('/navigator/?mode=general&source=bookmarks')
    page.locator('.catalog-result-options > summary').click()
    page.locator('[data-gallery-columns-option="1"]').click()
    card = page.locator('[data-card-source="bookmarks"]').first
    expect(card.locator('h3')).to_be_visible(timeout=1500)
    expect(card.locator('h3')).to_have_text('book')
    expect(card.locator('.navigator-favorite')).to_be_visible()
    expect(card.locator('.gallery-original-link')).to_be_visible()
    assert card.locator('h3').bounding_box()['x'] > card.locator('.gallery-card-media').bounding_box()['x']
    frame(page)
    page.keyboard.press('Escape')
    capture(page, width, 'list')
    check_card_menu(page, card)
    toggle = page.locator('[data-list-toggle]')
    toggle.click()
    expect(toggle).to_have_attribute('aria-pressed', 'false')
    toggle.click()
    expect(card.locator('h3')).to_be_visible()


def test_quick_add_urls_and_file(desktop):
    page, width = desktop
    page.goto('/navigator/?mode=general&source=resources')
    opener = page.locator('[data-quick-add]')
    opener.click()
    dialog = page.locator('#quick-add')
    result = dialog.get_by_role('status')
    submit = dialog.locator('[type=submit]')
    dialog.locator('[name=url]').fill('https://example.test/one')
    dialog.locator('[name=title]').fill('First article')
    submit.click()
    expect(result).to_contain_text('新增 1 筆')
    dialog.get_by_text('批次貼上').click()
    dialog.locator('textarea').fill('https://example.test/one\nhttps://example.test/two\ninvalid')
    capture(page, width, 'quick-add')
    submit.click()
    expect(result).to_contain_text('新增 1 筆，重複 1 筆，略過 0 筆，失敗 1 筆')
    expect(result).to_contain_text('第 3 行')
    dialog.locator('[data-method=file]').click()
    dialog.locator('[type=file]').set_input_files({
        'name': 'links.txt', 'mimeType': 'text/plain', 'buffer': b'https://example.test/three'})
    submit.click()
    expect(result).to_contain_text('新增 1 筆')
    dialog.locator('[type=file]').set_input_files({
        'name': 'export.html', 'mimeType': 'text/html',
        'buffer': b'<DL><DT><A HREF="https://example.test/four">Fourth</A></DL>'})
    with page.expect_response('**/api/imports/chrome') as upload:
        submit.click()
    assert upload.value.json()['created'] == 1
    dialog.locator('[data-method=chrome]').click()
    with page.expect_response('**/api/imports/chrome') as sync:
        submit.click()
    assert sync.value.json()['created'] == 1
    page.keyboard.press('Escape')
    expect(opener).to_be_focused()
    page.reload()
    expect(page.locator('[data-navigator-item]')).to_have_count(5)
    expect(page.locator('h3').filter(has_text='First article')).to_be_visible()
    frame(page)
