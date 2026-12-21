"""Daily discovery over an unchanged, synthetic Eagle library."""
from dataclasses import replace
from collections import Counter

from bs4 import BeautifulSoup

from test_home_discovery_engine import discovery_library
from src.flowinone.catalog import daily, home_cache
from src.flowinone.catalog.browse import CatalogService
from src.flowinone.catalog.home_discovery import HomeDiscoveryService
from src.flowinone.catalog.query import CatalogQuery
from src.flowinone.catalog.navigator_warmup import NavigatorWarmWorker
from src.flowinone.catalog.reading import ordered_rows


def test_weighted_mix_balances_people_series_and_topics():
    # One collection has hundreds of works by the same person.
    groups = {f'work-{i}': (('people', str(i % 30)), ('series', str(i % 30)),
                            ('topics', str(i % 10))) for i in range(300)}
    groups.update({f'common-{i}': groups['work-0'] for i in range(400)})
    order = daily.mix(groups, groups, 'day-one')
    assert len(order) == len(set(order)) == len(groups)
    assert order == daily.mix(list(reversed(groups)), groups, 'day-one')
    assert order != daily.mix(groups, groups, 'day-two')
    first = [groups[item] for item in order[:24]]
    assert len({labels[0] for labels in first}) == 24
    assert len({labels[1] for labels in first}) == 24
    assert max(Counter(labels[2] for labels in first).values()) <= 4
    assert daily.mix(['uncredited'], {}, 'seed') == ['uncredited']


def test_daily_scoped_pages_neighbors_and_rollover(discovery_library, monkeypatch):
    _, client, db, ids = discovery_library
    service = CatalogService(db)
    monkeypatch.setattr(daily, 'today', lambda: 700000)
    def listing():
        html = BeautifulSoup(client.get('/navigator/?source=eagle&mode=nsfw').data, 'html.parser')
        assert html.select_one('#navigator-sort option[selected]')['value'] == 'daily'
        return [node['data-navigator-item'] for node in html.select('[data-navigator-item]')]
    initial = listing()
    assert set(initial) == {ids[f'eagle-{i}'] for i in range(6)}
    query = CatalogQuery.create(sort='daily', mode='nsfw', sources=['eagle'], limit=2)
    assert [row['id'] for row in ordered_rows(service, query)] == initial
    assert service.ordered_neighbors(query, initial[2], 3)['next'] == initial[3]
    monkeypatch.setattr(daily, 'today', lambda: 700001)
    assert listing() != initial
    # The old cursor and seed still identify the prior day's order.
    for reverse in (True, False):
        page = replace(query, reverse=reverse)
        seen = []
        while True:
            result = service.list(page, include_facets=False)
            seen.extend(item['id'] for item in result['items'])
            if not result['next_cursor']:
                break
            page = replace(page, cursor=result['next_cursor'])
        assert seen == (initial[::-1] if reverse else initial)


def test_prepared_daily_order_reused_and_invalidated(discovery_library, monkeypatch):
    _, _, db, _ = discovery_library
    service = CatalogService(db)
    query = CatalogQuery.create(mode='nsfw', sources=['eagle'], sort='daily')
    monkeypatch.setattr(CatalogService, 'has_large_inventory', lambda self: True)
    monkeypatch.setattr('src.flowinone.catalog.navigator_warmup.is_eagle_available', lambda: True)
    with home_cache.publishing():
        home_cache.store(db, 'navigator:revision', (service.catalog_revision(),), True)
    worker = NavigatorWarmWorker(db)
    assert worker.warm_once()
    assert not worker.warm_once()
    expected = service.list(query)['items']
    service._browse_cache.clear()
    with monkeypatch.context() as patch:
        def unexpected_mix(*args):
            raise AssertionError('Prepared daily order was rebuilt')
        patch.setattr(daily, 'mix', unexpected_mix)
        assert service.list(query)['items'] == expected
    service.record_event(expected[0]['id'], 'hide')
    assert expected[0]['id'] not in {row['id'] for row in service.list(query)['items']}


def test_home_rotation_ignores_collection_size_and_respects_overlap(monkeypatch):
    entries = [dict(key=str(i), kind='topic', label=str(i), content_kind='video',
                    count=3, members={i}, new_count=0, pinned=i == 0, sort_order=0,
                    last_visited_at='') for i in range(30)]
    entries.append({**entries[0], 'key': 'alias', 'pinned': False})
    def selection():
        shelves = HomeDiscoveryService.shelves(entries)
        return [row['key'] for row in shelves['featured'] + shelves['topics']]
    monkeypatch.setattr('src.flowinone.catalog.home_discovery.today', lambda: 700000)
    first = selection()
    assert first[0] == '0' and 'alias' not in first
    entries[4]['count'] = 10000
    assert selection() == first
    monkeypatch.setattr('src.flowinone.catalog.home_discovery.today', lambda: 700001)
    assert set(selection()) != set(first)
