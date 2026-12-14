"""Dedicated process runtime for Flowinone background workers."""

from __future__ import annotations

import logging
import signal
import threading
from collections.abc import Callable

from src.file_handler.thumbnails.worker import ThumbnailWorker

from .catalog.watch import CatalogSourceWatcher
from .resource_library.database import backup_database_if_due
from .resource_library.worker import ResourceWorker


LOGGER = logging.getLogger(__name__)


class WorkerRuntime:
    """Own long-running workers outside the Flask/Werkzeug process lifecycle."""

    def __init__(
        self,
        *,
        thumbnail_worker: ThumbnailWorker | None = None,
        resource_worker: ResourceWorker | None = None,
        source_watcher: CatalogSourceWatcher | None = None,
    ) -> None:
        self.thumbnail_worker = thumbnail_worker or ThumbnailWorker()
        self.resource_worker = resource_worker or ResourceWorker()
        database = getattr(self.resource_worker, "database", None)
        self.source_watcher = source_watcher or (
            CatalogSourceWatcher(database) if database is not None else None
        )
        from .catalog.home_warmup import HomeWarmWorker
        from .catalog.navigator_warmup import NavigatorWarmWorker
        self.home_warmup = HomeWarmWorker(database) if database is not None else None
        self.navigator_warmup = NavigatorWarmWorker(database) if database is not None else None
        self.stop_event = threading.Event()
        self._threads: list[threading.Thread] = []

    def stop(self) -> None:
        self.stop_event.set()
        self.thumbnail_worker.stop()
        self.resource_worker.stop()
        if self.source_watcher is not None:
            self.source_watcher.stop()
        if self.home_warmup is not None:
            self.home_warmup.stop()
        if self.navigator_warmup is not None:
            self.navigator_warmup.stop()

    @staticmethod
    def _run(name: str, target: Callable[[], None]) -> None:
        try:
            target()
        except Exception:
            LOGGER.exception("%s stopped unexpectedly", name)

    def _run_database_backups(self) -> None:
        while not self.stop_event.is_set():
            try:
                snapshot = backup_database_if_due(self.resource_worker.database.path)
                if snapshot:
                    LOGGER.info("database backup: %s", snapshot)
            except Exception:
                LOGGER.exception("database backup failed")
            self.stop_event.wait(3600)

    def run_forever(self) -> None:
        self._threads = [
            threading.Thread(
                target=self._run,
                args=("thumbnail worker", self.thumbnail_worker.run_forever),
                name="flowinone-thumbnail-runtime",
            ),
            threading.Thread(
                target=self._run,
                args=("resource worker", self.resource_worker.run_forever),
                name="flowinone-resource-runtime",
            ),
        ]
        if self.source_watcher is not None:
            self._threads.append(
                threading.Thread(
                    target=self._run,
                    args=("catalog source watcher", self.source_watcher.run_forever),
                    name="flowinone-catalog-watch-runtime",
                )
            )
        if getattr(self.resource_worker, "database", None) is not None:
            self._threads.append(
                threading.Thread(target=self._run_database_backups, name="flowinone-database-backup")
            )
        if self.home_warmup is not None:
            self._threads.append(threading.Thread(target=self._run,
                args=('home preparation', self.home_warmup.run_forever), name='flowinone-home-warmup'))
        if self.navigator_warmup is not None:
            self._threads.append(threading.Thread(target=self._run,
                args=('Navigator preparation', self.navigator_warmup.run_forever), name='flowinone-navigator-warmup'))
        for thread in self._threads:
            thread.start()

        try:
            while not self.stop_event.wait(0.5):
                # Both workers belong to one runtime. If either exits (including
                # a second process losing the thumbnail runtime lease), stop the
                # other one instead of leaving a partial/duplicate worker set.
                if not all(thread.is_alive() for thread in self._threads):
                    LOGGER.warning("worker runtime stopping because one worker exited")
                    break
        finally:
            self.stop()
            for thread in self._threads:
                thread.join(timeout=5)


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    runtime = WorkerRuntime()

    def stop_runtime(_signum, _frame) -> None:
        runtime.stop()

    signal.signal(signal.SIGINT, stop_runtime)
    signal.signal(signal.SIGTERM, stop_runtime)
    runtime.run_forever()


if __name__ == "__main__":
    main()
