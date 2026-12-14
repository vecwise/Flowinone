"""Book-level metadata, editing context and related albums."""

from collections import defaultdict
from dataclasses import replace
from urllib.parse import urlencode

from flask import request, url_for
from sqlalchemy import text

from .albums import album_detail_link
from .discovery import DiscoveryService
from .folders import eagle_folder_paths
from .presentation import visible_items
from .query import CatalogQuery
from .query_params import query_pairs
from .series import series_navigation
from .site_domains import site_domain_from_url
from .targets import BrowseTarget

EDITABLE_FIELDS = ('people', 'topics')
RECOMMENDATION_LIMIT = 14
RELATED_ROW_SIZE = 5


def search_scope(query):
    """Start a new album search in the current mode and sources."""
    return CatalogQuery.create(channel='album', mode=query.mode, sources=query.sources)


def _browse_url(query):
    return url_for('catalog.navigator_page') + '?' + urlencode(query_pairs(query))


def _fields(item, key):
    field = item['classification']['fields'].get(key, {})
    return [v for v in field.get('values', ()) if v and '\n' not in v and '\r' not in v] if not field.get('conflict') else []


def _tags(item):
    return [tag for tag in item['tags'] if ',' not in tag]


def _recommendation_tags(item):
    from .quick_explore import TECHNICAL_TAG

    return [tag for tag in _tags(item) if not TECHNICAL_TAG.match(tag)]


def _partial_people(item, whole_book_names):
    counts = item['classification']['member_fields'].get('people', {}).get('counts', {})
    return [name for name in sorted(counts) if name not in whole_book_names and '\n' not in name and '\r' not in name]


def _metadata(item, scope, domain):
    rows = []
    for key, label in (('people', '人物'), ('tags', '標籤'), ('topics', '題材'),
                       ('country', '作品地區'), ('site_domain', '原始網站')):
        if key == 'tags':
            links = [(tag, replace(scope, tags=(tag,)), False) for tag in _tags(item)]
        elif key == 'site_domain':
            links = [(domain, replace(scope, site_domain=domain), False)] if domain else []
        else:
            values = _fields(item, key)
            links = [(v, replace(scope, attribute=(f'{key}={v}',)), False) for v in values]
            if key == 'people':
                links.extend((v, replace(scope, attribute=(f'people={v}',), attribute_scope='members'), True)
                             for v in _partial_people(item, values))
        if links:
            rows.append({'label': label, 'links': [(value, _browse_url(target), partial)
                                                  for value, target, partial in links]})
    return rows


def _recommendations(service, item, scope, back, domain):
    limit = RECOMMENDATION_LIMIT
    matches = defaultdict(set)
    # Reuse Catalog's exact facet predicates, including effective fields and aliases.
    with service.database.engine.connect() as conn:
        def collect(query, field):
            sql, params = service.membership_query(query)
            candidates = conn.execute(text(f'''SELECT i.id FROM ({sql}) eligible
                JOIN catalog_items i ON i.id=eligible.id WHERE i.id<>:current_album
                ORDER BY i.captured_at DESC,i.id LIMIT :candidate_limit'''),
                {**params, 'current_album': item['id'], 'candidate_limit': limit}).scalars()
            for item_id in candidates:
                matches[item_id].add(field)

        people = _fields(item, 'people')
        for name in people[:6]:
            collect(replace(scope, attribute=(f'people={name}',)), 'people')
        for name in _partial_people(item, people)[:6]:
            collect(replace(scope, attribute=(f'people={name}',), attribute_scope='members'), 'member_people')
        tags = _recommendation_tags(item)
        if tags:
            collect(replace(scope, tags=tuple(tags[:24])), 'tags')
        for topic in _fields(item, 'topics')[:4]:
            collect(replace(scope, attribute=(f'topics={topic}',)), 'topics')

    keys = ('people', 'member_people', 'tags', 'topics')
    ranked = sorted(matches, key=lambda item_id: tuple(key not in matches[item_id] for key in keys))[:limit]
    reasons = {'people': '同人物', 'member_people': '部分頁面有同人物', 'tags': '共同標籤', 'topics': '共同題材'}
    related = []
    if ranked:
        batch = service.list(replace(scope, limit=limit), candidate_ids=tuple(ranked), include_facets=False)['items']
        by_id = {book['id']: book for book in batch}
        for item_id in ranked:
            if item_id in by_id:
                reason = next(reasons[key] for key in keys if key in matches[item_id])
                related.append({**by_id[item_id], 'recommendation_reason': reason})
    if len(related) < limit:
        seen = {item['id'], *(book['id'] for book in related)}
        candidates = DiscoveryService(service.database).related_items(item['id'], limit=limit, context=scope)
        for book in candidates:
            if book['id'] not in seen:
                related.append(book)
                seen.add(book['id'])
    if domain and len(related) < limit:
        seen = {item['id'], *(book['id'] for book in related)}
        same_site = service.list(replace(scope, site_domain=domain, limit=limit + 1), include_facets=False)['items']
        related.extend({**book, 'recommendation_reason': '同原始網站'} for book in same_site if book['id'] not in seen)
    cards = visible_items(service, {'items': related[:limit]}, scope)
    for card in cards:
        card['album_detail_uri'] = album_detail_link(card, scope, return_to=back)
    return cards


def _related_sections(service, item, scope, back):
    groups = []
    for value in _fields(item, 'people'):
        query = replace(scope, attribute=(f'people={value}',))
        batch = service.list(replace(query, limit=RELATED_ROW_SIZE + 1), include_facets=False)
        candidates = [book for book in batch['items'] if book['id'] != item['id']]
        cards = visible_items(service, {'items': candidates[:RELATED_ROW_SIZE]}, query)
        for card in cards:
            card['album_detail_uri'] = album_detail_link(card, scope, return_to=back)
            card['recommendation_reason'] = '同人物'
        if cards:
            groups.append({'name': value, 'url': _browse_url(query), 'cards': cards})
    return [{'key': 'people', 'label': '同人物', 'groups': groups}] if groups else []


def detail_context(service, item, query, back, *, external=False, next_book=None):
    search = search_scope(query)
    scope = replace(search, archive=query.archive)
    back = back or _browse_url(scope)
    domain = site_domain_from_url(item.get('original_url'))
    if not domain and item['item_type'] == 'album':
        domain = service.eagle_album_site_domains(
            scope, eagle_allowed=service._eagle_allowed()).get(item['id'], '')
    sections = _related_sections(service, item, scope, back)
    section_ids = {card['id'] for section in sections for group in section['groups'] for card in group['cards']}
    related = [card for card in _recommendations(service, item, scope, back, domain) if card['id'] not in section_ids]
    next_card = None
    if next_book:
        next_card = {**next_book, 'album_detail_uri': next_book['launch_uri'],
                     'recommendation_reason': '同主題下一本', 'continue_collection': True}
        related = [card for card in related if card['id'] != next_book['id']]
    eagle_paths = []
    if item.get('is_eagle_album'):
        folder = BrowseTarget.parse(query.target)
        eagle_paths = eagle_folder_paths(service, [folder.reference], scope)
    return {'item': item, 'metadata': _metadata(item, search, domain), 'search_url': _browse_url(search),
            'back': back, 'external': external, 'eagle_paths': eagle_paths,
            'series': series_navigation(service, item['id'], scope),
            'related': related, 'related_sections': sections, 'next_card': next_card}


def editor_context(fields, action, error=None):
    by_key = {field['key']: field for field in fields}
    context = {'editor_action': action, 'classification_error': error,
               'fields': [by_key[key] for key in EDITABLE_FIELDS if key in by_key]}
    if error:
        context['submitted'] = request.form
    return context
