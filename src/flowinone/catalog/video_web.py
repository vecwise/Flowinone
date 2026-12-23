"""The video channel's shared viewing page."""

from dataclasses import replace
from math import isfinite
from urllib.parse import parse_qs, urlencode, urlsplit

from src.flowinone.web.browse_urls import safe_browse_return
from flask import abort, render_template, request, url_for
from sqlalchemy import text

from src.flowinone.web.browse_modes import current_mode
from src.flowinone.web.detail_recommendations import browse_return, detail_query
from src.flowinone.web.ui import SOURCE_LABELS

from .bookmark_media import bookmark_media_links
from .browse import CatalogService
from .folders import eagle_folder_paths, local_root
from .http import bp, _database
from .presentation import visible_items
from .query import CatalogQuery
from .query_params import query_pairs
from .reading import ReadingService
from .recommendation_activity import prepare_cards, visit_context
from .series import SERIES_PREFIX, series_navigation
from .site_domains import site_domain_from_url
from .targets import BrowseTarget, BrowseTargetService
from .topic_collection_web import topic_cards
from .video_cast import split_cast_note
from .video_durations import video_duration_label
from .video_face_candidates import video_face_candidates
from .video_metadata import video_metadata_context
from .video_playback import video_option, video_watch_url
from .video_playlists import containing_playlists, playlist_navigation, series_playlist_navigation
from .video_recommendations import related_videos

RELATED_PAGE_SIZE = 20


def _watch_query():
    explicit_scope = request.endpoint == 'catalog.video_watch' and 'source' in request.args
    return replace(detail_query(inherit_browse=not explicit_scope), channel='video', media='video',
                   mode=current_mode(), album_reading=False)


def _watch_back(query):
    return browse_return() or url_for('catalog.navigator_page') + '?' + urlencode(query_pairs(query))


def _origin_video_id(catalog, source, key, local_source):
    with catalog.database.engine.connect() as conn:
        rows = conn.execute(text("""
            SELECT o.catalog_item_id,o.detail_uri
            FROM catalog_origins o JOIN catalog_items i ON i.id=o.catalog_item_id
            WHERE o.source_kind=:source AND (o.source_key=:key OR o.source_path=:key)
              AND o.stale=0 AND i.media_category='video'
            ORDER BY o.source_key=:key DESC, o.id
        """), {'source': source, 'key': key}).mappings().all()
    if source == 'local':
        root = local_root(local_source)
        for row in rows:
            src = parse_qs(urlsplit(row['detail_uri'] or '').query).get('src', ['external'])[0]
            if src == local_source or (root is not None and local_root(src) == root):
                return row['catalog_item_id']
        return None
    return rows[0]['catalog_item_id'] if rows else None


def render_source_video(source, key, metadata, media, *, local_source=None, folder_ids=()):
    """Keep validated source URLs as aliases of the shared viewer, even before indexing."""
    database = _database()
    catalog = CatalogService(database)
    query = _watch_query()
    item_id = _origin_video_id(catalog, source, key, local_source)
    original = media.get('original_url')
    option = {
        'source': media.get('source_url'), 'embed': '',
        'original': original if site_domain_from_url(original) else None,
    }
    facts = (str(metadata.get('ext') or '').upper(), media.get('size_display'), media.get('modified_time'))
    raw = {
        'option': option,
        'download_url': media.get('download_url'),
        'poster': media.get('thumbnail_route'),
        'file_facts': [value for value in facts if value],
        'folder_ids': folder_ids,
        'back': browse_return() or safe_browse_return(media.get('parent_url')) or _watch_back(query),
    }
    if item_id:
        return _render_watch(catalog, item_id, query, raw=raw)
    title = metadata.get('name') or media.get('name') or '影片'
    description = metadata.get('description')
    if source == 'eagle' and isinstance(description, str):
        description, _ = split_cast_note(description)
    tags = [
        (tag, url_for('catalog.navigator_page', channel='video', mode=query.mode, source=query.sources, tags=tag))
        for tag in metadata.get('tags') or ()
    ]
    return render_template(
        'video_watch.html', title=f'{title} · Flowinone',
        item={'title': title, 'launch_source_label': SOURCE_LABELS[source],
              'thumbnail_ref': raw['poster'], 'card_description': description},
        option=option, back_url=raw['back'], video_download=raw['download_url'],
        file_facts=raw['file_facts'], source_tag_links=tags,
        eagle_paths=eagle_folder_paths(catalog, folder_ids, album_return=request.full_path.rstrip('?')),
    )


@bp.get('/watch/<item_id>/')
def video_watch(item_id):
    return _render_watch(CatalogService(_database()), item_id, _watch_query())


def _render_watch(catalog, item_id, query, *, raw=None):
    visibility = CatalogQuery.create(
        mode=query.mode, sources=query.sources, channel='video', archive=query.archive,
    )
    # Only the requested video bypasses mode. Series, playlists and recommendations
    # still use the original browsing scope.
    if not catalog.matching_ids(replace(visibility, mode=''), [item_id]):
        abort(404)
    try:
        item = catalog.get(item_id)
    except LookupError:
        abort(404)
    cards = visible_items(catalog, {'items': [item]}, replace(query, mode=''))
    if not cards:
        abort(404)
    item = cards[0]
    option = raw['option'] if raw else video_option(item, query.mode)
    if raw and raw['poster']:
        item['thumbnail_ref'] = raw['poster']
    parent = raw['back'] if raw else _watch_back(query)
    series = series_navigation(catalog, item_id, visibility)
    explicit_sources = request.args.getlist('source') if request.endpoint == 'catalog.video_watch' else []
    fragment = request.headers.get('X-Flowinone-Fragment')
    if fragment != 'video-related':
        playlist_offset = request.args.get('playlist_offset', 0, type=int) if fragment == 'video-playlist' else 0
        if not 0 <= playlist_offset <= 2**31:
            abort(400)
        origin = browse_return()
        playlist_scope = query
        if explicit_sources and origin:
            playlist_scope = replace(detail_query(), channel='video', media='video', mode=query.mode, album_reading=False)
        navigation = playlist_navigation(catalog, item_id, playlist_scope, origin, playlist_offset)
        if not navigation and series:
            navigation = series_playlist_navigation(catalog, item_id, visibility, series, playlist_offset)
        if not navigation and not origin:
            navigation = playlist_navigation(catalog, item_id, query, parent, playlist_offset)
        if fragment == 'video-playlist':
            if not navigation:
                abort(404)
            return render_template('components/_video_playlist_cards.html', item=item,
                                   playlist_navigation=navigation)
    related_scope = query
    if query.target.startswith(f'collection:{SERIES_PREFIX}'):
        # The episode list already provides the contents of this collection.
        related_scope = replace(query, target='')
    series_ids = tuple(entry['id'] for entry in series['entries']) if series else ()
    related_page = max(1, request.args.get('related_page', 1, type=int))
    offset = (related_page - 1) * RELATED_PAGE_SIZE
    candidates = related_videos(catalog, item, related_scope, limit=RELATED_PAGE_SIZE + 1,
                                offset=offset, series_ids=series_ids)
    related = visible_items(
        catalog, {'items': candidates[:RELATED_PAGE_SIZE]}, related_scope,
    )
    related_next_url = None
    if len(candidates) > RELATED_PAGE_SIZE:
        pairs = [(key, value) for key, value in request.args.items(multi=True) if key not in {'related_page', 'mode'}]
        pairs += [('mode', query.mode), ('related_page', related_page + 1)]
        path = url_for(request.endpoint, **request.view_args)
        related_next_url = f'{path}?{urlencode(pairs)}#related'
    for card in related:
        card['watch_uri'] = video_watch_url(card['id'], query.mode, parent,
                                           sources=query.sources if explicit_sources else None)
        card['duration_label'] = video_duration_label(card.get('duration_seconds'))
    prepare_cards(related, related_scope, item_id, 'video', 'watch_uri', rank_offset=offset)
    recommendations = {'related': related, 'related_next_url': related_next_url,
                       'related_scope_key': related_scope.filter_signature()}
    if fragment == 'video-related':
        return render_template('components/_video_related.html', **recommendations)
    targets = BrowseTargetService(catalog.database).for_item(
        item_id, sources=query.sources, eagle_allowed=catalog._eagle_allowed(), context=query,
    )
    folder_ids = [BrowseTarget.parse(entry['target']).reference for entry in targets if entry['kind'] == 'eagle_folder']
    if raw and raw['folder_ids']:
        folder_ids = raw['folder_ids']
    progress = None
    if option['source'] and item['item_type'] == 'video':
        progress_scope = replace(visibility, mode=item['browse_mode'])
        progress = {
            'item_id': item_id,
            'query': progress_scope.public_dict(),
            'context': (query if query.mode == progress_scope.mode else progress_scope).public_dict(),
            'progress': ReadingService(catalog.database).get(item_id),
            'progress_url': url_for('catalog.reading_progress_update', item_id=item_id, mode=progress_scope.mode),
        }
    if progress:
        start = request.args.get('t', type=float)
        if start is not None and isfinite(start) and start >= 0:
            progress['start_time'] = start
    links = []
    video_switch = None
    if request.endpoint == 'eagle.view_eagle_video':
        video_switch = ('前往影片播放頁', video_watch_url(item_id, query.mode, parent, sources=('eagle',)))
    elif item.get('launch_source') == 'eagle' and not raw:
        video_switch = ('EAGLE 影片', url_for('eagle.view_eagle_video', item_id=item['eagle_key'],
                                              mode=query.mode, source='eagle', return_to=parent))
    if item.get('launch_source') in {'bookmarks', 'resources'}:
        links = bookmark_media_links(catalog, item_id, query.mode, return_to=origin)
    return render_template(
        'video_watch.html', title=f"{item['title']} · Flowinone",
        item=item, option=option, back_url=parent, **recommendations,
        bookmark_media_links=links,
        playlist_navigation=navigation,
        playlists=containing_playlists(catalog, item_id, visibility),
        topic_collections=topic_cards(catalog, item_id, visibility),
        video_metadata=video_metadata_context(catalog, item, visibility, targets),
        video_face_groups=video_face_candidates(catalog, item_id, visibility, origin) if progress else [],
        eagle_paths=eagle_folder_paths(catalog, folder_ids, album_return=request.full_path.rstrip('?')),
        video_switch=video_switch,
        series=series,
        recommendation_visit=visit_context(item_id, query, 'video', observable=bool(option['source'])),
        video_download=raw['download_url'] if raw else option['source'],
        file_facts=raw['file_facts'] if raw else (),
        media_reader=progress, duration_label=video_duration_label(item.get('duration_seconds')),
    )
