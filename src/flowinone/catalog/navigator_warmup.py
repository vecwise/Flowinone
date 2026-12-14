"""Prepare exact Navigator aggregates outside the request and sync paths."""
from itertools import product
import logging
from threading import Event

from src.file_handler.eagle_integration import is_eagle_available

from .browse import CatalogService
from .channels import CHANNEL_LABELS
from .home_cache import publishing
from .query import CATALOG_SOURCES, CatalogQuery
from .quick_explore import ROWS, choice_query, topic_queries
from .workbench import bookmark_folder_tree, source_folder_trees

LOGGER = logging.getLogger(__name__)


def _common_queries(eagle_available):
    active_sources = tuple(source for source in CATALOG_SOURCES if source != 'eagle' or eagle_available)
    priority = CatalogQuery.create(channel='video', mode='h', sources=active_sources)
    yield priority
    primary = (('bookmarks',), CATALOG_SOURCES, ('eagle',))
    for channel in ('', *CHANNEL_LABELS):
        scopes = primary if channel else (*primary, ('local',), ('resources',))
        if not eagle_available:
            scopes = tuple(tuple(source for source in scope if source != 'eagle') for scope in scopes)
        for mode, sources in product(('h', 'non-h', 'music'), dict.fromkeys(filter(None, scopes))):
            query = CatalogQuery.create(channel=channel, mode=mode, sources=sources)
            if query != priority:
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
        context = revision, allowed, available
        if context == self.completed:
            return False
        with publishing():
            for query in _common_queries(available):
                if self.stop_event.is_set() or service.catalog_revision() != revision:
                    return False
                prepare_page = query.channel == 'video'
                page = service.list(query, include_items=False, prepare_first_page=prepare_page,
                                    include_explore_choices=prepare_page)
                for field, _label in ROWS:
                    service.quick_explore_choices(choice_query(query, field), field)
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
                    source_folder_trees(self.database, query, eagle_allowed=available)
        if service.catalog_revision() != revision:
            return False
        self.completed = context
        LOGGER.info('Navigator background preparation complete')
        return True

    def run_forever(self):
        if self.stop_event.wait(2):
            return
        while not self.stop_event.is_set():
            try:
                self.warm_once()
            except Exception:
                LOGGER.exception('Navigator preparation will retry; live browsing remains available')
            self.stop_event.wait(5)
