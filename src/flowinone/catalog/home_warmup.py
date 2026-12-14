"""Low-priority home preparation in the existing dedicated worker runtime."""
from datetime import datetime, timezone
import logging
import os
from threading import Event

from .browse import CatalogService
from .home_cache import publishing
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
                datetime.now(timezone.utc).date().isoformat(),
                tuple(str(HomePreferenceService(self.database).list(mode)) for mode in ('h','non-h','music')))

    def warm_once(self):
        context = self.context()
        if context == self.completed:
            return False
        with publishing():
            service = HomeDiscoveryService(self.database)
            # Common single-source choices and all sources. Other combinations
            # continue through the same exact live queries on demand.
            for mode in ('h','non-h','music'):
                for sources in (('eagle',), CATALOG_SOURCES, ('bookmarks',), ('local',), ('resources',)):
                    if self.stop_event.is_set():
                        return False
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
