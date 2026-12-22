"""Book-level metadata, editing context and related albums."""

from collections import defaultdict
from dataclasses import replace
import json
import re
from urllib.parse import urlencode, urlsplit

from flask import request, url_for
from sqlalchemy import bindparam, text

from .albums import album_detail_link
from .classification import labelled_values
from .album_title_recommendations import related_album_titles, unique_album_installments
from .discovery import DiscoveryService
from .folders import eagle_folder_paths
from .presentation import visible_items
from .query import CatalogQuery
from .query_params import query_pairs
from .recommendation_tag_roles import translation_credit
from .recommendation_tags import ALBUM_RANKING, ALBUM_TAGS_ONLY, BASELINE, WEIGHTED_TAGS, album_tag_matches
from .series import series_navigation
from .site_domains import album_site_domains_sql, site_domain_from_url
from .targets import BrowseTarget, BrowseTargetService

EDITABLE_FIELDS = ('people', 'topics')
RECOMMENDATION_LIMIT = 14
RELATED_ROW_SIZE = 5


def search_scope(query):
    """Start a new album search in the current mode and sources."""
    return CatalogQuery.create(channel='music' if query.mode == 'music' else 'album',
                               media='album', mode=query.mode, sources=query.sources)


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
                       ('country', '作品地區'), ('site_domain', '同站相簿')):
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


def _face_group_metadata(service, item, scope):
    if item.get('item_type') != 'album' or 'eagle' not in scope.sources or not service._eagle_allowed():
        return None
    library = BrowseTargetService(service.database).eagle_library()
    with service.database.engine.connect() as conn:
        group = conn.execute(text("""SELECT group_id FROM catalog_album_face_profiles
            WHERE library=:library AND album_id=:album"""), {'library': library, 'album': item['id']}).scalar()
        if not group:
            return None
        query = replace(scope, target=BrowseTarget('face_group', group).key)
        sql, params = service.membership_query(query)
        count = conn.execute(text(f'SELECT COUNT(*) FROM ({sql})'), params).scalar()
        if count < 2:
            return None
        crop = conn.execute(text(f"""
            SELECT o.catalog_item_id photo, c.x, c.y, c.zoom
            FROM ({sql}) eligible
            JOIN album_face_crops c ON c.album_id=eligible.id
            JOIN catalog_origins o ON o.source_kind='eagle' AND o.source_key=c.photo_key AND o.stale=0
            JOIN catalog_album_members m ON m.album_id=c.album_id AND m.member_id=o.catalog_item_id
            ORDER BY c.album_id=:current_album DESC, c.quality DESC, c.album_id LIMIT 1
        """), {**params, 'current_album': item['id']}).first()

    portrait = {'kind': 'people', 'label': '同', 'cover': ''}
    if crop:
        from .home_discovery import HomeDiscoveryService
        covers = HomeDiscoveryService(service.database).covers(
            [{'key': group, 'sample_ids': [crop.photo]}], ('eagle',))
        if covers.get(group):
            portrait.update(cover=covers[group][0]['url'], frame=(crop.x, crop.y, crop.zoom))
    return {'portrait': portrait, 'url': _browse_url(query), 'count': count}


def _recommendations(service, item, scope, back, domain, excluded, *, ranking):
    limit = RECOMMENDATION_LIMIT
    matches = defaultdict(set)
    weighted = {}
    title_clues = {}
    primary = set()
    deduplicate = ranking == ALBUM_RANKING
    clean = ranking in {ALBUM_TAGS_ONLY, ALBUM_RANKING}
    keys = ('people', 'member_people', 'tags', 'topics') if ranking == BASELINE else (
        'people', 'member_people', 'topics', 'tags', 'legacy_tags', 'author', 'artist', 'title')

    def rank_key(item_id):
        return (item_id not in primary, *(key not in matches[item_id] for key in keys),
                -weighted.get(item_id, (0,))[0])

    excluded_json = json.dumps(sorted(excluded))
    # Reuse Catalog's exact facet predicates, including effective fields and aliases.
    with service.database.engine.connect() as conn:
        def collect(query, field, *, fill=False):
            count = 4 - len(matches) if fill else limit
            if count <= 0:
                return
            sql, params = service.membership_query(query)
            candidates = list(conn.execute(text(f'''SELECT i.id FROM ({sql}) eligible
                JOIN catalog_items i ON i.id=eligible.id
                WHERE i.id NOT IN (SELECT value FROM json_each(:excluded_albums))
                ORDER BY i.captured_at DESC,i.id LIMIT :candidate_limit'''),
                {**params, 'excluded_albums': json.dumps(sorted(excluded | matches.keys())) if fill else excluded_json,
                 'candidate_limit': limit if fill else count}).scalars())
            if fill:
                candidates = unique_album_installments(conn, candidates, excluded | matches.keys())[:count]
            for item_id in candidates:
                matches[item_id].add(field)

        people = _fields(item, 'people')
        for name in people[:6]:
            if not deduplicate or not translation_credit(name):
                collect(replace(scope, attribute=(f'people={name}',)), 'people')
        for name in _partial_people(item, people)[:6]:
            if not deduplicate or not translation_credit(name):
                collect(replace(scope, attribute=(f'people={name}',), attribute_scope='members'), 'member_people')
        if ranking == BASELINE:
            tags = _recommendation_tags(item)
            if tags:
                collect(replace(scope, tags=tuple(tags[:24])), 'tags')
        else:
            weighted = album_tag_matches(conn, service, item['id'], scope, excluded, limit * 3,
                                         clean=clean, domain=domain, exclude_translators=deduplicate)
            for item_id in weighted:
                matches[item_id].add('tags')
        for topic in _fields(item, 'topics')[:4]:
            if not deduplicate or not translation_credit(topic):
                collect(replace(scope, attribute=(f'topics={topic}',)), 'topics')
        if ranking == WEIGHTED_TAGS and len(matches) < limit and (tags := _recommendation_tags(item)):
            collect(replace(scope, tags=tuple(tags[:24])), 'legacy_tags')
        if deduplicate:
            unique = unique_album_installments(conn, sorted(matches, key=rank_key), excluded)
            matches = defaultdict(set, ((item_id, matches[item_id]) for item_id in unique))
        if deduplicate and len(matches) < 4:
            primary = set(matches)
            for field in ('author', 'artist'):
                for name in _fields(item, field)[:4]:
                    if not translation_credit(name):
                        collect(replace(scope, attribute=(f'{field}={name}',)), field, fill=True)
            if len(matches) < 4:
                title_clues = dict(related_album_titles(conn, service, item, scope, domain,
                                                        excluded | set(matches), 4 - len(matches)))
                for item_id in title_clues:
                    matches[item_id].add('title')

    ranked = sorted(matches, key=rank_key)[:limit]
    reasons = {'people': '同人物', 'member_people': '部分頁面有同人物', 'tags': '共同標籤',
               'topics': '共同題材', 'legacy_tags': '共同標籤', 'author': '同作者', 'artist': '同繪師',
               'title': '標題線索'}
    related = []
    if ranked:
        batch = service.list(replace(scope, limit=limit), candidate_ids=tuple(ranked), include_facets=False)['items']
        by_id = {book['id']: book for book in batch}
        for item_id in ranked:
            if item_id in by_id:
                key = next(key for key in keys if key in matches[item_id])
                reason = reasons[key]
                if key == 'tags' and item_id in weighted:
                    _, label, from_pages = weighted[item_id]
                    reason = f'頁面共同標籤：{label}' if from_pages else f'共同標籤：{label}'
                if key == 'title':
                    reason = f'標題線索：{title_clues[item_id]}'
                related.append({**by_id[item_id], 'recommendation_reason': reason})
    seen = excluded | {book['id'] for book in related}
    # Historical rankers are retained for comparisons of the original lists.
    if not clean and len(related) < limit:
        candidates = DiscoveryService(service.database).related_items(item['id'], limit=limit + len(excluded), context=scope)
        for book in candidates:
            if book['id'] not in seen:
                related.append(book)
                seen.add(book['id'])
                if len(related) == limit:
                    break
    if not clean and domain and len(related) < limit:
        same_site = service.list(replace(scope, site_domain=domain, limit=limit + len(excluded)),
                                 include_facets=False)['items']
        related.extend({**book, 'recommendation_reason': '同原始網站'} for book in same_site if book['id'] not in seen)
    cards = visible_items(service, {'items': related[:limit]}, scope)
    for card in cards:
        card['reader_uri'] = card['album_detail_uri'] = album_detail_link(card, scope, return_to=back)
    return cards


def _related_sections(service, item, scope, back, excluded):
    groups = []
    for value in _fields(item, 'people'):
        query = replace(scope, attribute=(f'people={value}',))
        batch = service.list(replace(query, limit=RELATED_ROW_SIZE + len(excluded)), include_facets=False)
        candidates = [book for book in batch['items'] if book['id'] not in excluded]
        cards = visible_items(service, {'items': candidates[:RELATED_ROW_SIZE]}, query)
        for card in cards:
            card['reader_uri'] = card['album_detail_uri'] = album_detail_link(card, scope, return_to=back)
            card['recommendation_reason'] = '同人物'
        if cards:
            groups.append({'name': value, 'url': _browse_url(query), 'cards': cards})
    return [{'key': 'people', 'label': '同人物', 'groups': groups}] if groups else []


def _page_url(value):
    if not isinstance(value, str):
        return None
    url = value.strip()
    if not url[:8].lower().startswith(('http://', 'https://')) or not site_domain_from_url(url):
        return None
    if '\\' in url or any(c.isspace() or ord(c) < 32 for c in url):
        return None
    parts = urlsplit(url)
    if parts.path in ('', '/') and not (parts.query or parts.fragment):
        return None
    if parts.username is not None or parts.path.lower().endswith(
            ('.jpg', '.jpeg', '.png', '.gif', '.webp', '.avif', '.bmp', '.svg')):
        return None
    return url


def _annotation_page(description):
    if not description:
        return None
    if direct := _page_url(description):
        return direct
    fields = labelled_values(description, include_previous=False)
    for key in ('galleryUrl', 'metadata.galleryUrl', 'metadata.page_url', 'metadata.url', 'source', 'url'):
        if url := _page_url(fields.get(key)):
            return url
    return None


def _album_original(service, item, *, infer=True):
    if url := _page_url(item.get('original_url')):
        return url
    for origin in item.get('origins', ()):
        if origin['source_kind'] == 'eagle' and not origin['stale'] and (url := _page_url(origin['original_url'])):
            return url
    # Browse rows carry the selected origin without loading the full origins list.
    if url := _page_url(item.get('menu_original')):
        return url
    if url := _annotation_page(item.get('description')):
        return url
    if not infer:
        return None
    return _member_originals(service, [item['id']]).get(item['id'])


def _photo_work(url):
    # Only collapse numbered photo routes under the very same numbered work.
    parts = urlsplit(url)
    if not parts.query and not parts.fragment and re.fullmatch(
            r'/[^/]+/[^/]+/[0-9]+/photo/[0-9]+/?', parts.path):
        return url.rsplit('/photo/', 1)[0]
    return url


def _member_originals(service, album_ids):
    if not album_ids:
        return {}
    candidates = defaultdict(set)
    with service.database.engine.connect() as conn:
        rows = conn.execute(text("""
            SELECT DISTINCT m.album_id, COALESCE(NULLIF(o.original_url,''), i.original_url) AS url,
                   n.raw_description AS note
            FROM catalog_album_members m
            CROSS JOIN catalog_items i ON i.id=m.member_id AND i.item_type='image'
                AND i.is_deleted=0 AND i.availability='available'
            CROSS JOIN catalog_origins o ON o.catalog_item_id=i.id AND o.source_kind='eagle' AND o.stale=0
            LEFT JOIN catalog_metadata_inputs n ON n.catalog_item_id=i.id AND n.source='eagle:'||o.source_key
            WHERE m.album_id IN :albums
        """).bindparams(bindparam('albums', expanding=True)), {'albums': album_ids})
        for row in rows:
            if candidate := _annotation_page(row.note) or _page_url(row.url):
                candidates[row.album_id].add(candidate)
    result = {}
    for key, urls in candidates.items():
        if len(urls) == 1:
            result[key] = next(iter(urls))
        elif len(works := {_photo_work(url) for url in urls}) == 1:
            result[key] = next(iter(works))
    return result


def decorate_album_originals(service, items):
    pending = {}
    for item in items:
        if not item.get('is_eagle_album'):
            continue
        url = _album_original(service, item, infer=False)
        item['original_uri'] = item['menu_original'] = url
        if not url:
            pending[item['id']] = item
    for key, url in _member_originals(service, list(pending)).items():
        pending[key]['original_uri'] = pending[key]['menu_original'] = url


def _site_domain(service, item):
    domain = site_domain_from_url(item.get('original_url'))
    if not domain and item['item_type'] == 'album' and service._eagle_allowed():
        with service.database.engine.connect() as conn:
            row = conn.execute(text(album_site_domains_sql(single=True)), {'album_id': item['id']}).first()
            domain = row.domain if row else ''
    return domain


def _next_card(next_book, series):
    if next_book:
        return {**next_book, 'album_detail_uri': next_book['launch_uri'],
                'recommendation_reason': '同主題下一本'}
    if series and series['next']:
        entry = series['next']
        return {**entry, 'reader_uri': entry['url'], 'album_detail_uri': entry['url'], 'recommendation_reason': '同系列下一本'}
    return None


def _related(service, item, scope, back, domain, next_book, series, *, ranking=ALBUM_RANKING):
    next_card = _next_card(next_book, series)
    excluded = {item['id']}
    if next_card:
        excluded.add(next_card['id'])
    sections = _related_sections(service, item, scope, back, excluded)
    excluded.update(card['id'] for section in sections for group in section['groups'] for card in group['cards'])
    related = _recommendations(service, item, scope, back, domain, excluded, ranking=ranking)
    return {'related': related, 'related_sections': sections, 'next_card': next_card}


def related_context(service, item, query, back, next_book, *, ranking=ALBUM_RANKING):
    scope = replace(search_scope(query), archive=query.archive)
    series = series_navigation(service, item['id'], scope) if not next_book else None
    return _related(service, item, scope, back or _browse_url(scope), _site_domain(service, item), next_book, series,
                    ranking=ranking)


def detail_context(service, item, query, back, *, external=False, next_book=None, defer_related=False):
    search = search_scope(query)
    scope = replace(search, archive=query.archive)
    back = back or _browse_url(scope)
    domain = _site_domain(service, item)
    eagle_paths = []
    eagle_folder_url = None
    if item.get('is_eagle_album'):
        folder = BrowseTarget.parse(query.target)
        eagle_paths = eagle_folder_paths(service, [folder.reference])
        eagle_folder_url = url_for('eagle.view_eagle_folder', eagle_folder_id=folder.reference,
                                   source=query.sources)
    series = series_navigation(service, item['id'], scope)
    from .topic_collection_web import topic_cards
    links = []
    if external and item.get('launch_source') in {'bookmarks', 'resources'}:
        from .bookmark_media import bookmark_media_links
        links = bookmark_media_links(service, item['id'], query.mode, return_to=back)
    original = item.get('original_uri') if external else _album_original(service, item, infer=not defer_related)
    metadata = _metadata(item, search, domain)
    return {'item': item, 'metadata': metadata, 'search_url': _browse_url(search),
            'original_page': original, 'face_group': _face_group_metadata(service, item, scope),
            'topic_collections': topic_cards(service, item['id'], query),
            'back': back, 'external': external, 'eagle_paths': eagle_paths, 'eagle_folder_url': eagle_folder_url,
            'bookmark_media_links': links,
            'series': series,
            **({} if defer_related else _related(service, item, scope, back, domain, next_book, series))}


def editor_context(fields, action, error=None):
    by_key = {field['key']: field for field in fields}
    context = {'editor_action': action, 'classification_error': error,
               'fields': [by_key[key] for key in EDITABLE_FIELDS if key in by_key]}
    if error:
        context['submitted'] = request.form
    return context
