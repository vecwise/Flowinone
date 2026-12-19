"""Source selection is scoped to the browsing URL."""

from pathlib import Path
from urllib.parse import parse_qs, urlsplit
import json
import os

from bs4 import BeautifulSoup
import pytest
from werkzeug.datastructures import MultiDict

from run import create_app
from src.flowinone.catalog.browse import CatalogService
from src.flowinone.catalog.sync import CatalogSyncService
from src.flowinone.resource_library.database import get_resource_database


@pytest.fixture
def collection(tmp_path, monkeypatch, automatic_eagle, automatic_local):
    monkeypatch.setattr("src.flowinone.catalog.blueprint.is_eagle_available", lambda: True)
    monkeypatch.setattr("src.flowinone.web.common.compute_feature_flags",
                        lambda: {"eagle": False, "chrome": False, "youtube": False, "db": False})
    app = create_app({"TESTING": True, "FLOWINONE_CATALOG_SYNC_INLINE": False,
                      "FLOWINONE_RESOURCE_DB_PATH": str(tmp_path / "sources.db"),
                      "FLOWINONE_RESOURCE_LINK_THUMBNAILS": False})
    database = get_resource_database(Path(app.config["FLOWINONE_RESOURCE_DB_PATH"]), migrate=True)
    sync = CatalogSyncService(database)
    ids = {}
    with database.engine.begin() as conn:
        for source in ("local", "eagle", "bookmarks", "resources"):
            for index in range(2):
                key = f"{source}-{index}"
                ids[key] = sync._upsert(
                    conn, identity_key=key, source_kind=source, source_key=key,
                    item_type="web_page" if source in {"bookmarks", "resources"} else "image",
                    title=f"Design {key}", detail_uri=f"https://example.com/{key}",
                    original_url=f"https://example.com/{key}",
                    metadata={"folder_path": "Art / Design"} if source == "bookmarks" else {},
                    tags=(("Design", "source"),), captured_at=f"2026-09-0{index + 1}",
                )
    return app.test_client(), CatalogService(database), ids


def page(client, path="/navigator/"):
    response = client.get(path, follow_redirects=True)
    assert response.status_code == 200
    return BeautifulSoup(response.data, "html.parser")


def select(client, sources, return_to="/navigator/", **extra):
    soup = page(client)
    token = soup.select_one('#global-source-form input[name="csrf_token"]')["value"]
    return client.post("/browse-sources/", data=MultiDict([
        ("csrf_token", token), ("return_to", return_to),
        *(("source", source) for source in sources), *extra.items(),
    ]))


def query(soup):
    return json.loads(soup.select_one("[data-navigator-query-payload]")["data-navigator-query-payload"])


def checked(soup):
    return {item["value"] for item in soup.select('#global-source-form input[name="source"][checked]')}


def results(soup):
    return {item["data-navigator-item"] for item in soup.select("[data-navigator-item]")}


def shortcut(client, key, return_to="/navigator/"):
    soup = page(client, return_to)
    form = soup.select_one('[data-source-shortcuts]')
    button = form.select_one(f'button[value="{key}"]')
    return client.post(form['action'], data={
        'csrf_token': form.select_one('[name=csrf_token]')['value'],
        'return_to': form.select_one('[name=return_to]')['value'],
        button['name']: button['value'],
    })


@pytest.mark.parametrize('ui', ['baseline', 'curator', 'workbench'])
def test_source_shortcuts_keep_search_paging_and_recommendations_in_selected_range(collection, ui):
    client, _, ids = collection
    root = f'/navigator/?ui={ui}&q=Design&sort=title&limit=1'
    for key in ('bookmarks', 'eagle', 'all'):
        response = shortcut(client, key, root)
        soup = page(client, response.location)
        sources = {'bookmarks', 'eagle', 'local', 'resources'} if key == 'all' else {key}
        assert set(query(soup)['sources']) == sources
        assert query(soup)['q'] == 'Design'
        assert query(soup)['sort'] == 'title'
        assert soup.select_one('[data-source-shortcut][aria-pressed=true]')['value'] == key
        assert soup.select_one('.channel-source-filter [data-source-shortcuts]')
        assert soup.select_one('form form') is None
        assert {node['value'] for node in soup.select('#navigator-query [name=source]')} == sources
        next_page = page(client, soup.select_one('[data-browse-next]')['href'])
        assert set(query(next_page)['sources']) == sources
        # Each API request carries its own source constraints.
        api = client.get('/api/catalog/items', query_string={'q': 'Design', 'source': sorted(sources), 'limit': 48}).json
        assert {item['id'] for item in api['items']} == {
            ids[f'{source}-{i}'] for source in sources for i in range(2)}
        anchor = 'bookmarks' if key == 'all' else key
        related = client.get(f"/api/catalog/items/{ids[anchor + '-0']}/related",
                             query_string={'source': sorted(sources), 'q': 'Design'}).json
        assert related['items']
        assert {item['launch_source'] for item in related['items']} <= sources


def test_custom_source_selection_does_not_appear_as_a_preset(collection):
    client, _, _ = collection
    response = select(client, ['bookmarks', 'local'])
    soup = page(client, response.location)
    assert soup.select_one('[data-source-shortcut][aria-pressed=true]') is None
    assert '目前：書籤＋本機' in soup.select_one('[data-source-shortcuts-status]').get_text()


@pytest.mark.parametrize('width', [1280, 1440])
@pytest.mark.parametrize('ui', ['baseline', 'curator', 'workbench'])
def test_source_shortcuts_desktop_journey(collection, width, ui):
    from threading import Thread
    from werkzeug.serving import make_server
    playwright = pytest.importorskip('playwright.sync_api')
    client, _, _ = collection
    server = make_server('127.0.0.1', 0, client.application, threaded=True)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f'http://127.0.0.1:{server.server_port}'
    review_dir = Path(os.environ['FLOWINONE_REVIEW_DIR']) if os.environ.get('FLOWINONE_REVIEW_DIR') else None
    errors = []
    try:
        with playwright.sync_playwright() as p:
            browser = p.chromium.launch(channel='chrome', headless=True)
            context = browser.new_context(viewport={'width': width, 'height': 900})
            page_ = context.new_page()
            page_.on('pageerror', lambda error: errors.append(str(error)))
            context.route('https://**/*', lambda route: route.fulfill(body='', content_type='text/html'))
            page_.goto(base + f'/navigator/?ui={ui}', wait_until='networkidle')
            other = context.new_page()
            other.on('pageerror', lambda error: errors.append(str(error)))
            other.goto(base + f'/navigator/?ui={ui}&limit=1&sort=title')
            other.locator('.channel-source-filter > summary').click()
            bookmarks = other.locator('[data-source-shortcuts] button[value=bookmarks]')
            with other.expect_navigation():
                bookmarks.click()
            shortcuts = page_.locator('[data-source-shortcuts]')
            source_menu = page_.locator('.channel-source-filter > summary')
            assert source_menu.is_visible()
            assert source_menu.bounding_box()['y'] < 300
            for key in ('bookmarks', 'eagle'):
                source_menu.click()
                button = shortcuts.locator(f'button[value="{key}"]')
                with page_.expect_navigation(wait_until='networkidle'):
                    if key == 'eagle':
                        button.focus()
                        button.press('Enter')
                    else:
                        button.click()
                playwright.expect(button).to_have_attribute('aria-pressed', 'true')
                playwright.expect(source_menu).to_be_focused()
                assert page_.locator('.navigator-advanced[open]').count() == 0
                page_.locator('#navigator-q').fill('Design')
                with page_.expect_navigation(wait_until='networkidle'):
                    page_.locator('#navigator-q').press('Enter')
                assert set(page_.locator('[data-navigator-item]').evaluate_all(
                    '(cards) => cards.map(card => card.dataset.cardSource)')) == {key}
                page_.locator('[data-navigator-item]').first.hover()
                page_.locator('[data-gallery-detail-open]').first.click()
                related = page_.locator('.navigator-detail-related-item')
                related.first.wait_for(state='visible')
                assert related.count() == 1
                assert key + '-' in related.first.inner_text()
                page_.keyboard.press('Escape')
                # The native dialog's close event restores focus asynchronously.
                playwright.expect(page_.locator('[data-gallery-detail-open]').first).to_be_focused()
                assert button.get_attribute('aria-pressed') == 'true'
            other.bring_to_front()
            other.reload()
            playwright.expect(bookmarks).to_have_attribute('aria-pressed', 'true')
            other.locator('#navigator-q').fill('Design')
            with other.expect_navigation():
                other.locator('#navigator-q').press('Enter')
            assert parse_qs(urlsplit(other.url).query)['source'] == ['bookmarks']
            next_href = other.locator('[data-browse-next]').get_attribute('href')
            assert parse_qs(urlsplit(next_href).query)['source'] == ['bookmarks']
            other.locator('[data-browse-next]').click()
            playwright.expect(other.locator('[data-card-source=bookmarks]')).to_have_count(2)
            other.goto(base + next_href)
            assert parse_qs(urlsplit(other.url).query)['source'] == ['bookmarks']
            playwright.expect(other.locator('[data-card-source=bookmarks]')).to_have_count(1)
            other.go_back()
            playwright.expect(bookmarks).to_have_attribute('aria-pressed', 'true')
            other.go_forward()
            playwright.expect(bookmarks).to_have_attribute('aria-pressed', 'true')
            assert 'cursor=' in other.url
            page_.bring_to_front()
            page_.reload()
            playwright.expect(shortcuts.locator('button[value=eagle]')).to_have_attribute('aria-pressed', 'true')
            if review_dir:
                review_dir.mkdir(parents=True, exist_ok=True)
                page_.screenshot(path=str(review_dir / f'sources-{ui}-{width}.png'))
            source_menu.click()
            with page_.expect_navigation(wait_until='networkidle'):
                shortcuts.locator('button[value=all]').click()
            assert page_.locator('[data-navigator-item]').count() == 8
            assert shortcuts.locator('button[value=all]').get_attribute('aria-pressed') == 'true'
            assert page_.evaluate('document.documentElement.scrollWidth <= innerWidth')
            assert not errors
            browser.close()
    finally:
        server.shutdown()
        thread.join(timeout=5)
        server.server_close()


def test_source_picker_is_folded_in_filters_without_nested_or_duplicate_forms(collection):
    client, _, _ = collection
    soup = page(client)
    assert checked(soup) == {"bookmarks", "local", "eagle", "resources"}
    assert soup.select_one(".app-header #global-source-form") is None
    assert soup.select_one(".navigator-advanced #global-source-form") is not None
    assert soup.select_one(".navigator-advanced[open]") is None
    assert soup.select_one("form form") is None
    assert len(soup.select('#global-source-form')) == 1
    assert len(soup.select('.navigator-query input[type=hidden][name=source]')) == 4
    assert soup.select_one('#global-source-form > button[type=submit]').get_text() == 'Apply／套用來源'
    assert soup.select_one('#global-source-form [data-global-source-all]')['type'] == 'button'


def test_home_source_selection_carries_into_search_and_directory(collection):
    client, _, _ = collection
    response = select(client, ['bookmarks'], '/home/?batch=2&page=3&q=Design')
    assert parse_qs(urlsplit(response.location).query) == {'source': ['bookmarks'], 'q': ['Design']}
    soup = page(client, response.location)
    assert checked(soup) == {'bookmarks'}
    assert soup.select_one('.home-search [name=source]')['value'] == 'bookmarks'
    assert checked(page(client, soup.select_one('.home-directory-link')['href'])) == {'bookmarks'}
    csrf = soup.select_one('#browse-mode-form [name=csrf_token]')['value']
    switched = client.post('/browse-mode/', data={'csrf_token': csrf, 'mode': 'nsfw', 'return_to': response.location})
    assert parse_qs(urlsplit(switched.location).query)['source'] == ['bookmarks']
    assert len(checked(page(client, '/home/'))) == 4


def test_source_urls_are_independent_even_with_a_legacy_cookie(collection):
    client, _, ids = collection
    response = select(client, ["bookmarks", "local"])
    assert response.status_code == 303
    assert not any(value.startswith("flowinone_browse_sources=")
                   for value in response.headers.getlist("Set-Cookie"))
    client.set_cookie("flowinone_browse_sources", "eagle")
    soup = page(client, response.location)
    assert checked(soup) == {"bookmarks", "local"}
    assert query(soup)["sources"] == ["local", "bookmarks"]
    assert results(soup) == {ids[f"{source}-{i}"] for source in ("local", "bookmarks") for i in range(2)}
    assert results(page(client, "/navigator/")) == set(ids.values())
    assert checked(page(client, "/navigator/?source=resources")) == {"resources"}


def test_source_change_retains_page_filters_and_invalidates_paging(collection):
    client, _, _ = collection
    response = select(client, ["bookmarks"],
        "/navigator/?q=Design&tags=design&sort=title&reverse=1&view=list&shape=square&limit=1&cursor=obsolete&resume_scroll=700&context=old#item-old")
    params = parse_qs(urlsplit(response.location).query)
    assert params["source"] == ["bookmarks"]
    for name, value in {"q": "Design", "tags": "design", "sort": "title", "reverse": "1", "shape": "square", "view": "list", "limit": "1"}.items():
        assert params[name] == [value]
    assert not ({"cursor", "resume_scroll", "context"} & params.keys())
    assert not urlsplit(response.location).fragment
    soup = page(client, response.location)
    next_link = soup.select_one(".gallery-pagination a")
    assert parse_qs(urlsplit(next_link["href"]).query)["source"] == ["bookmarks"]
    assert checked(page(client, next_link["href"])) == {"bookmarks"}


def test_reset_and_context_clear_keep_sources_but_remove_local_filters(collection):
    client, _, _ = collection
    soup = page(client, "/navigator/?q=Design&tags=design&type=web_page&source=bookmarks")
    links = [soup.select_one('.navigator-query-actions a'), soup.select_one('.current-context-controls a')]
    for link in links:
        reset = page(client, link["href"])
        values = query(reset)
        assert values["sources"] == ["bookmarks"]
        assert not values["q"] and not values["tags"] and not values["type"]


def test_header_search_and_saved_views_use_their_own_sources(collection):
    client, service, _ = collection
    saved = service.save_search("Design URLs", {"sources": ["resources"], "tags": ["design"]})
    management = page(client, "/library/sources/?source=bookmarks")
    assert checked(management) == {"bookmarks"}
    assert management.select_one('.search-container input[name=source]')["value"] == "bookmarks"
    assert len(checked(page(client, management.select_one('.app-brand')["href"]))) == 4
    soup = page(client, f"/navigator/views/{saved['id']}/")
    assert query(soup)["sources"] == ["resources"]
    assert query(soup)["tags"] == ["design"]
    assert soup.select_one('.current-context strong').get_text() == "Design URLs"
    assert all(parse_qs(urlsplit(link["href"]).query)["source"] == ["resources"]
               for link in soup.select('.navigator-topic-list a.navigator-chip'))


def test_folder_navigation_does_not_silently_enable_bookmarks(collection):
    client, _, ids = collection
    soup = page(client, "/navigator/?source=local")
    folder = soup.select_one('.navigator-folder-card')
    assert parse_qs(urlsplit(folder["href"]).query)["source"] == ["local"]
    empty = page(client, folder["href"])
    assert not results(empty)
    assert checked(empty) == {"local"}
    assert "目前來源未包含書籤" in empty.get_text()
    response = select(client, ["local"], folder["href"], source_action="add_bookmarks")
    restored = page(client, response.location)
    assert checked(restored) == {"local", "bookmarks"}
    assert results(restored) == {ids["bookmarks-0"], ids["bookmarks-1"]}


def test_all_sources_is_a_separate_action(collection):
    client, _, ids = collection
    response = select(client, ["bookmarks"], "/navigator/?source=bookmarks", source_action="all")
    assert len(checked(page(client, response.location))) == 4
    assert results(page(client)) == set(ids.values())


def test_read_apis_and_recommendations_respect_selected_origins(collection):
    client, _, ids = collection
    payload = client.get("/api/catalog/items?source=bookmarks").get_json()
    assert {item["id"] for item in payload["items"]} == {ids["bookmarks-0"], ids["bookmarks-1"]}
    related = client.get(f"/api/catalog/items/{ids['bookmarks-0']}/related?source=bookmarks").get_json()
    assert {item["id"] for item in related["items"]} == {ids["bookmarks-1"]}
    assert all(item["launch_source"] == "bookmarks" for item in related["items"])
    assert client.get(f"/api/catalog/items/{ids['local-0']}?source=bookmarks").status_code == 404


@pytest.mark.parametrize("sources", [[], ["bogus"], ["local", "bogus"]])
def test_invalid_selection_does_not_change_the_original_url(collection, sources):
    client, _, _ = collection
    original = "/navigator/?source=bookmarks"
    assert select(client, sources, original).status_code == 400
    assert checked(page(client, original)) == {"bookmarks"}


@pytest.mark.parametrize("return_to", ["https://example.com/", "//example.com/", "/api/catalog/items", "/missing/"])
def test_preference_post_rejects_external_or_non_page_redirects(collection, return_to):
    client, _, _ = collection
    response = select(client, ["local"], return_to)
    assert urlsplit(response.location).path == "/navigator/"
    assert not urlsplit(response.location).netloc


def test_selection_uses_existing_csrf_boundary(collection):
    client, _, _ = collection
    assert client.post("/browse-sources/", data={"source": "local"}).status_code == 403
    assert client.get_cookie("flowinone_browse_sources") is None
