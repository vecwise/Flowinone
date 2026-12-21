"""Prepare exact Navigator aggregates outside the request and sync paths."""
from itertools import product
import logging
from threading import Event

from src.file_handler.eagle_integration import is_eagle_available

from .browse import CatalogService
from .daily import today
from .channels import CHANNEL_LABELS, MEDIA_CHANNELS, MODE_CHANNELS
from .home_cache import build_lock, has, publishing, store
from .query import CATALOG_SOURCES, CatalogQuery
from .quick_explore import ROWS, choice_query, topic_queries
from .workbench import bookmark_folder_tree, source_folder_trees

LOGGER = logging.getLogger(__name__)


def _common_queries(eagle_available):
    active_sources = tuple(source for source in CATALOG_SOURCES if source != 'eagle' or eagle_available)
    priorities = tuple(CatalogQuery.create(channel=channel, mode='nsfw', sources=active_sources)
                       for channel in ('video', '', 'album'))
    yield from priorities
    primary = (('bookmarks',), CATALOG_SOURCES, ('eagle',))
    for channel in ('', *CHANNEL_LABELS):
        scopes = primary if channel else (*primary, ('local',), ('resources',))
        if not eagle_available:
            scopes = tuple(tuple(source for source in scope if source != 'eagle') for scope in scopes)
        modes = (channel,) if channel in MODE_CHANNELS else ('nsfw', 'general') if channel in MEDIA_CHANNELS else ('nsfw', 'general', 'music')
        for mode, sources in product(modes, dict.fromkeys(filter(None, scopes))):
            query = CatalogQuery.create(channel=channel, mode=mode, sources=sources)
            if query not in priorities:
                yield query


class NavigatorWarmWorker:
    def __init__(self, database):
        self.database = database
        self.stop_event = Event()
        self.completed = None

    def stop(self):
        self.stop_event.set()

    def warm_once(self):
        if self.stop_event.is_set() or any(
            state.get('status') in {'syncing', 'retrying'} for state in self.database.catalog_sync_status().values()
        ):
            return False
        probe = CatalogService(self.database)
        allowed = probe._eagle_allowed()
        available = allowed and is_eagle_available()
        service = CatalogService(self.database, eagle_allowed=allowed)
        revision = service.catalog_revision()
        context = revision, allowed, available, today()
        if context == self.completed:
            return False
        queries = tuple(_common_queries(available))
        large = service.has_large_inventory()
        if large:
            # Daily rankings expire independently of revision-bound facets.
            scopes = [tuple(s for s in CATALOG_SOURCES if s != 'eagle' or available)]
            if available:
                scopes.append(('eagle',))
            media_sources = ('bookmarks', 'eagle') if available else ('bookmarks',)
            targets = [*product(scopes, ('video', '', 'album')),
                       (media_sources, 'video'), (media_sources, 'album')]
            with publishing():
                for scope, channel in targets:
                    if self.stop_event.is_set() or service.catalog_revision() != revision:
                        return False
                    service.prepare_daily(CatalogQuery.create(
                        mode='nsfw', sources=scope, channel=channel, sort='daily'))
        if has(self.database, 'navigator:revision', (revision,)) or (not large and self._has_legacy_cache(service, queries)):
            self.completed = context
            return True
        with publishing():
            for query in queries:
                if self.stop_event.is_set() or service.catalog_revision() != revision:
                    return False
                with build_lock(self.database, 'navigator', service._navigator_cache_context(query)):
                    if self.stop_event.is_set() or service.catalog_revision() != revision:
                        return False
                    self._prepare_query(service, query, available)
                if large and self.stop_event.wait(.05):
                    return False
            if service.catalog_revision() != revision:
                return False
            store(self.database, 'navigator:revision', (revision,), True)
        self.completed = context
        LOGGER.info('Navigator background preparation complete')
        return True

    def _prepare_query(self, service, query, eagle_available):
        prepare_page = query.channel == 'video'
        page = service.list(query, include_items=False, prepare_first_page=prepare_page,
                            include_explore_choices=prepare_page)
        service.quick_explore_rows(query)
        previews_left = 3 if prepare_page else 0
        for _tag, topic in topic_queries(query, page['facets']):
            result = service.list(topic, include_items=False, include_facets=False,
                                  prepare_first_page=previews_left > 0)
            if previews_left and result['total_estimate']:
                previews_left -= 1
        if prepare_page:
            if 'bookmarks' in query.sources:
                bookmark_folder_tree(self.database, mode=query.mode, media=query.channel)
                service.folder_children(context=query)
            source_folder_trees(self.database, query, eagle_allowed=eagle_available)

    def _has_legacy_cache(self, service, queries):
        """Recognize already prepared databases without loading cache payloads."""
        if not queries:
            return False
        primary = service._navigator_cache_context(queries[0])
        if has(self.database, 'navigator:total', primary) or has(self.database, 'navigator:facets', primary):
            return True
        local = CatalogQuery.create(mode='nsfw', sources=('local',))
        return has(self.database, 'navigator:total', service._navigator_cache_context(local))

    def run_forever(self):
        if self.stop_event.wait(2):
            return
        while not self.stop_event.is_set():
            try:
                self.warm_once()
            except Exception:
                LOGGER.exception('Navigator preparation will retry; live browsing remains available')
            self.stop_event.wait(5)
