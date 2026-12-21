"""Low-priority home preparation in the existing dedicated worker runtime."""
from datetime import datetime, timezone
import logging
import os
from threading import Event

from .browse import CatalogService
from .daily import today
from .home_cache import has, publishing
from .home_discovery import HomeDiscoveryService
from .home_preferences import HomePreferenceService
from .query import CATALOG_SOURCES, CatalogQuery

LOGGER = logging.getLogger(__name__)


class HomeWarmWorker:
    def __init__(self, database):
        self.database = database
        self.stop_event = Event()
        self.completed = None

    def stop(self):
        self.stop_event.set()

    def context(self):
        service = CatalogService(self.database)
        return (service._browse_cache_context(CatalogQuery.create()),
                datetime.now(timezone.utc).date().isoformat(), today(),
                tuple(str(HomePreferenceService(self.database).list(mode)) for mode in ('nsfw','general','music')))

    def warm_once(self):
        if self.stop_event.is_set() or any(
            state.get('status') in {'syncing', 'retrying'} for state in self.database.catalog_sync_status().values()
        ):
            return False
        from .topic_collections import TopicCollectionService
        TopicCollectionService(self.database).refresh()
        context = self.context()
        if context == self.completed:
            return False
        service = HomeDiscoveryService(self.database)
        revision = service.catalog.catalog_revision()
        modes = ('nsfw', 'general', 'music')
        anchor = CatalogQuery.create(mode='nsfw', sources=('local',))
        # A revision-bound cache hit is enough to leave missing day/source
        # scopes to the page that needs them. The anchor ignores activity-only
        # revisions, which still invalidate the page's own exact cache key.
        large = service.catalog.has_large_inventory()
        if not large and (has(self.database, 'navigator:total', service.catalog._navigator_cache_context(anchor)) or any(
            has(self.database, 'candidates', service.candidates.context(mode)) for mode in modes
        )):
            self.completed = context
            return True
        with publishing():
            # Common single-source choices and all sources. Other combinations
            # continue through the same exact live queries on demand.
            for sources in (CATALOG_SOURCES, ('eagle',), ('bookmarks',), ('local',), ('resources',)):
                for mode in modes:
                    if self.stop_event.is_set() or (large and revision != service.catalog.catalog_revision()):
                        return False
                    if large:
                        service.prepare_entries(mode, sources, 24)
                    else:
                        service.entries(mode, sources, discovery_limit=24)
                    # Yield between scopes; never hold a DB write during work.
                    if self.stop_event.wait(.05):
                        return False
        if self.context() == context:
            self.completed = context
        LOGGER.info('Collection home background preparation complete')
        return True

    def run_forever(self):
        if os.environ.get('FLOWINONE_HOME_WARMUP','1').lower() in {'0','false','no'}:
            self.stop_event.wait()
            return
        # Web/worker startup is not held up by aggregate preparation.
        if self.stop_event.wait(2):
            return
        while not self.stop_event.is_set():
            try:
                self.warm_once()
            except Exception:
                LOGGER.exception('Home preparation will retry; live browsing remains available')
            self.stop_event.wait(30)
