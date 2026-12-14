"""The video channel's shared viewing page."""

from dataclasses import replace

from flask import abort, render_template, url_for

from src.flowinone.web.browse_modes import current_mode
from src.flowinone.web.detail_recommendations import browse_return, detail_query

from .browse import CatalogService
from .folders import eagle_folder_paths
from .http import bp, _database
from .presentation import visible_items
from .query import CatalogQuery
from .reading import ReadingService
from .series import SERIES_PREFIX, series_navigation
from .targets import BrowseTarget, BrowseTargetService
from .video_durations import video_duration_label
from .video_metadata import video_metadata_context
from .video_playback import video_option, video_watch_url
from .video_recommendations import related_videos


@bp.get('/watch/<item_id>/')
def video_watch(item_id):
    database = _database()
    catalog = CatalogService(database)
    query = replace(detail_query(), channel='video', media='video', mode=current_mode(), album_reading=False)
    visibility = CatalogQuery.create(
        mode=query.mode, sources=query.sources, channel='video', archive=query.archive,
    )
    if not catalog.matching_ids(visibility, [item_id]):
        abort(404)
    try:
        item = catalog.get(item_id)
    except LookupError:
        abort(404)
    cards = visible_items(catalog, {'items': [item]}, query)
    if not cards:
        abort(404)
    item = cards[0]
    option = video_option(item, query.mode)
    parent = browse_return() or url_for(
        'catalog.navigator_page', channel='video', mode=query.mode, source=query.sources,
        archive=query.archive if query.archive != 'active' else None,
    )
    series = series_navigation(catalog, item_id, visibility)
    related_scope = query
    if query.target.startswith(f'collection:{SERIES_PREFIX}'):
        # The episode list already provides the contents of this collection.
        related_scope = replace(query, target='')
    series_ids = tuple(entry['id'] for entry in series['entries']) if series else ()
    related = visible_items(
        catalog, {'items': related_videos(catalog, item, related_scope, series_ids=series_ids)}, related_scope,
    )
    for card in related:
        card['watch_uri'] = video_watch_url(card['id'], query.mode, parent)
        card['duration_label'] = video_duration_label(card.get('duration_seconds'))
    targets = BrowseTargetService(database).for_item(
        item_id, sources=query.sources, eagle_allowed=catalog._eagle_allowed(), context=query,
    )
    folder_ids = [BrowseTarget.parse(entry['target']).reference for entry in targets if entry['kind'] == 'eagle_folder']
    progress = None
    if option['source']:
        progress = {
            'item_id': item_id,
            'query': visibility.public_dict(),
            'context': query.public_dict(),
            'progress': ReadingService(database).get(item_id),
            'progress_url': url_for('catalog.reading_progress_update', item_id=item_id, mode=query.mode),
        }
    return render_template(
        'video_watch.html', title=f"{item['title']} · Flowinone",
        item=item, option=option, back_url=parent, related=related,
        video_metadata=video_metadata_context(catalog, item, visibility, targets),
        eagle_paths=eagle_folder_paths(catalog, folder_ids, visibility),
        series=series,
        media_reader=progress, duration_label=video_duration_label(item.get('duration_seconds')),
    )
