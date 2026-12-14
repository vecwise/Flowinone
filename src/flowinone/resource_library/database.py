"""Database lifecycle and transaction helpers for the Resource Library."""

from __future__ import annotations

import os
import sqlite3
import tempfile
import threading
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator, Optional

from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import Connection, Engine, create_engine, event, text
from sqlalchemy.orm import Session, sessionmaker

from .fts import ResourceSearchIndex
from .settings import PROJECT_ROOT, get_resource_settings


def sqlite_url(path: Path) -> str:
    """Build a SQLAlchemy SQLite URL for an absolute filesystem path."""
    return f"sqlite+pysqlite:///{path.expanduser().resolve()}"


def upgrade_database(path: Path) -> None:
    """Upgrade one Resource Library database to the latest Alembic revision."""
    resolved = path.expanduser().resolve()
    resolved.parent.mkdir(parents=True, exist_ok=True)
    config = _alembic_config(resolved)
    if resolved.exists():
        expected = ScriptDirectory.from_config(config).get_current_head()
        # Repair databases produced by the earliest development migration, where
        # SQLite kept non-transactional DDL but rolled back Alembic's version row.
        with closing(sqlite3.connect(resolved)) as connection, connection:
            revisions = _database_revisions(connection)
            if revisions == (expected,):
                return
            tables = {
                str(row[0])
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
            if not revisions and {"alembic_version", "resources", "resource_origins", "processing_jobs"} <= tables:
                connection.execute(
                    "INSERT INTO alembic_version(version_num) VALUES (?)",
                    ("0001_resource_library",),
                )
    from alembic import command

    command.upgrade(config, "head")


def _backup_directory(path: Path, directory: Path | None = None) -> Path:
    data = get_resource_settings().data_dir
    configured = os.environ.get("FLOWINONE_DB_BACKUP_DIR", "").strip()
    default = data.with_name(f"{data.name}-backups") if path.is_relative_to(data) else path.parent / "backups"
    backup_dir = (directory or (Path(configured) if configured else default)).expanduser().resolve()
    if backup_dir.is_relative_to(data):
        raise ValueError("Flowinone 資料庫備份必須放在 data 目錄外。")
    return backup_dir


def backup_database(path: Path, directory: Path | None = None) -> Path | None:
    """Publish a dated snapshot outside the configured data directory."""
    resolved = path.expanduser().resolve()
    if not resolved.is_file():
        return None
    backup_dir = _backup_directory(resolved, directory)
    backup_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    backup_path = backup_dir / f"{resolved.stem}-{timestamp}{resolved.suffix}.bak"
    _copy_database(resolved, backup_path)
    return backup_path


def backup_database_if_due(path: Path) -> Path | None:
    """Maintain two rolling snapshots without touching dated manual backups."""
    resolved = path.expanduser().resolve()
    backup_dir = _backup_directory(resolved)
    slots = [backup_dir / f"{resolved.stem}-daily-{index}{resolved.suffix}.bak" for index in (1, 2)]
    stamps = [slot.stat().st_mtime if slot.is_file() else 0 for slot in slots]
    if max(stamps) > datetime.now(timezone.utc).timestamp() - 86_400:
        return None
    backup_dir.mkdir(parents=True, exist_ok=True)
    destination = slots[stamps.index(min(stamps))]
    _copy_database(resolved, destination)
    return destination


def restore_database(backup: Path, path: Path) -> Path:
    """Restore to a missing path while Flowinone is shut down."""
    resolved = path.expanduser().resolve()
    if any(os.path.lexists(f"{resolved}{suffix}") for suffix in ("", "-wal", "-shm", "-journal")):
        raise FileExistsError(f"還原位置已有資料庫或 SQLite 附屬檔：{resolved}")
    resolved.parent.mkdir(parents=True, exist_ok=True)
    _copy_database(backup.expanduser().resolve(), resolved, restore=True)
    return resolved


def _copy_database(source_path: Path, destination_path: Path, *, restore: bool = False) -> None:
    fd, temporary = tempfile.mkstemp(dir=destination_path.parent, prefix=".flowinone-db-", suffix=".tmp")
    os.close(fd)
    try:
        with closing(sqlite3.connect(source_path.as_uri() + "?mode=ro", uri=True)) as source:
            with closing(sqlite3.connect(temporary)) as destination:
                source.backup(destination)
                destination.execute("PRAGMA journal_mode=DELETE")
                if destination.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
                    raise ValueError("SQLite 資料庫完整性檢查失敗。")
                if restore:
                    tables = {row[0] for row in destination.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                    if not {"alembic_version", "resources", "catalog_items"} <= tables:
                        raise ValueError("這個備份缺少 Flowinone 主資料庫的資料表。")
        if restore:
            # An exclusive link protects any database created at the destination during the copy.
            os.link(temporary, destination_path)
        else:
            os.replace(temporary, destination_path)
    finally:
        Path(temporary).unlink(missing_ok=True)


class DatabaseUpgradeRequired(RuntimeError):
    """Raised when runtime access finds an absent or out-of-date schema."""


def _alembic_config(path: Path) -> Config:
    config = Config(str(PROJECT_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(PROJECT_ROOT / "migrations"))
    config.set_main_option("sqlalchemy.url", sqlite_url(path))
    return config


def _database_revisions(connection: sqlite3.Connection) -> tuple[str, ...]:
    if connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='alembic_version'"
    ).fetchone():
        return tuple(str(row[0]) for row in connection.execute(
            "SELECT version_num FROM alembic_version LIMIT 2"
        ))
    return ()


def ensure_database_current(path: Path) -> None:
    """Fail closed instead of changing schema during an HTTP request."""
    resolved = path.expanduser().resolve()
    expected = ScriptDirectory.from_config(_alembic_config(resolved)).get_current_head()
    revisions = ()
    if resolved.is_file():
        with closing(sqlite3.connect(resolved)) as connection:
            revisions = _database_revisions(connection)
    if revisions != (expected,):
        current = ", ".join(revisions) or "none"
        raise DatabaseUpgradeRequired(
            "Resource database schema is not current "
            f"(found {current}, expected {expected}). "
            "Run `flask --app run resources-db-upgrade` before starting the app."
        )


class ResourceDatabase:
    """Own the SQLAlchemy engine, migrations, and scoped transactions."""

    def __init__(self, path: Path, *, migrate: bool = True):
        self.path = path.expanduser().resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        # SQLite permits concurrent readers but only one writer.  Flowinone has
        # Flask request threads plus background resource workers, so serialize
        # their writes in-process instead of making them race until SQLite's
        # busy timeout expires (which is especially easy to hit on Windows).
        self._write_lock = threading.RLock()
        self._catalog_sync_lock = threading.RLock()
        self._catalog_sync_status_lock = threading.Lock()
        self._catalog_sync_status: dict[str, dict[str, Any]] = {}
        if migrate:
            upgrade_database(self.path)

        self.engine = create_engine(
            sqlite_url(self.path),
            future=True,
            connect_args={"timeout": 30, "check_same_thread": False},
        )
        event.listen(self.engine, "connect", self._configure_connection)
        event.listen(self.engine, "commit", self._publish_catalog_classification)
        self._session_factory = sessionmaker(
            bind=self.engine,
            class_=Session,
            expire_on_commit=False,
            autoflush=False,
        )

    def _publish_catalog_classification(self, conn: Connection) -> None:
        from src.flowinone.catalog.media import refresh_media_categories
        from src.flowinone.catalog.modes import ModeService

        mode_changed = ModeService.refresh(conn)
        media_changed = refresh_media_categories(conn)
        if mode_changed or media_changed:
            from src.flowinone.catalog.browse import CatalogService

            CatalogService.mark_browse_data_changed(self, connection=conn)

    @staticmethod
    def _configure_connection(dbapi_connection, _connection_record) -> None:
        from src.flowinone.ordering import natural_sort_key
        from src.flowinone.catalog.modes import mode_hostname
        from src.flowinone.catalog.site_domains import site_domain_from_url
        from src.flowinone.catalog.recommendation_tag_roles import tag_names_site
        dbapi_connection.create_function("flowinone_natural_key", 1, natural_sort_key, deterministic=True)
        from src.flowinone.catalog.aliases import normalized
        from src.flowinone.catalog.search import label_matches
        dbapi_connection.create_function('flowinone_label',1,normalized,deterministic=True)
        dbapi_connection.create_function('flowinone_search_label', 2, label_matches, deterministic=True)
        dbapi_connection.create_function('flowinone_mode_hostname', 1, mode_hostname, deterministic=True)
        dbapi_connection.create_function('flowinone_site_domain', 1, site_domain_from_url, deterministic=True)
        dbapi_connection.create_function('flowinone_tag_names_site', 2, tag_names_site, deterministic=True)
        from src.flowinone.catalog.preferences import similarity_score
        dbapi_connection.create_function('flowinone_preference_score', 4, similarity_score, deterministic=True)
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys=ON")
            cursor.execute("PRAGMA busy_timeout=30000")
            cursor.execute("PRAGMA journal_mode=WAL")
        finally:
            cursor.close()

    @contextmanager
    def session(self, *, write: bool = True) -> Iterator[Session]:
        """Commit a unit of work, serializing it when it can write.

        Read-only callers should pass ``write=False`` so WAL-mode reads can
        continue while a long Catalog projection is being rebuilt.
        """
        lock = self._write_lock if write else _NOOP_LOCK
        with lock:
            session = self._session_factory()
            try:
                yield session
                session.commit()
            except Exception:
                session.rollback()
                raise
            finally:
                session.close()

    @contextmanager
    def write_transaction(self) -> Iterator[Connection]:
        """Open one SQLAlchemy write transaction without competing threads."""
        with self._write_lock:
            with self.engine.begin() as connection:
                yield connection

    @contextmanager
    def catalog_sync(self) -> Iterator[None]:
        """Allow only one full Catalog synchronization at a time."""
        with self._catalog_sync_lock:
            yield

    def set_catalog_sync_status(self, source: str, **state: Any) -> None:
        """Publish transient per-source progress without requiring a DB write.

        SQLite cannot persist a ``retrying`` row while another process owns the
        writer lock.  Keeping this small process-local snapshot lets Navigator
        report the retry immediately and also preserves a final lock failure for
        the lifetime of the app process.
        """
        with self._catalog_sync_status_lock:
            self._catalog_sync_status[source] = dict(state)

    def catalog_sync_status(self) -> dict[str, dict[str, Any]]:
        """Return an isolated snapshot of transient Catalog sync progress."""
        with self._catalog_sync_status_lock:
            return {
                source: dict(state)
                for source, state in self._catalog_sync_status.items()
            }

    @contextmanager
    def raw_write_connection(self):
        """Return a pooled DB-API connection guarded for a manual transaction."""
        with self._write_lock:
            connection = self.engine.raw_connection()
            try:
                yield connection
            finally:
                connection.close()

    def dispose(self) -> None:
        """Release pooled SQLite connections."""
        self.engine.dispose()
        with self._catalog_sync_status_lock:
            self._catalog_sync_status.clear()

    def sync_fts(self, resource_id: str, *, extracted_text: str = "") -> None:
        """Replace one resource's denormalized FTS row."""
        with self.write_transaction() as conn:
            row = conn.execute(
                text(
                    """
                    SELECT title, summary_one_line, summary_short,
                           why_this_matters
                    FROM resources WHERE id=:resource_id
                    """
                ),
                {"resource_id": resource_id},
            ).mappings().first()
            index = ResourceSearchIndex(conn)
            index.delete(resource_id)
            if row:
                index.insert(
                    resource_id, title=row["title"] or "",
                    summary_one_line=row["summary_one_line"] or "",
                    summary_short=row["summary_short"] or "",
                    why_this_matters=row["why_this_matters"] or "",
                    extracted_text=extracted_text or "",
                )


_DATABASES: dict[Path, ResourceDatabase] = {}
_DATABASES_LOCK = threading.Lock()


class _NoopLock:
    def __enter__(self):
        return self

    def __exit__(self, _exc_type, _exc_value, _traceback) -> None:
        return None


_NOOP_LOCK = _NoopLock()


def get_resource_database(
    path: Optional[Path] = None, *, migrate: bool = True
) -> ResourceDatabase:
    """Return one database instance per path, migrating only when requested."""
    settings = get_resource_settings()
    if path is None:
        settings.ensure_directories()
    resolved = (path or settings.database_path).expanduser().resolve()
    with _DATABASES_LOCK:
        database = _DATABASES.get(resolved)
        if database is None:
            if not migrate:
                ensure_database_current(resolved)
            database = ResourceDatabase(resolved, migrate=migrate)
            _DATABASES[resolved] = database
        return database


def clear_database_cache() -> None:
    """Dispose cached engines; primarily useful for isolated tests."""
    with _DATABASES_LOCK:
        for database in _DATABASES.values():
            database.dispose()
        _DATABASES.clear()


__all__ = [
    "ResourceDatabase",
    "DatabaseUpgradeRequired",
    "backup_database",
    "clear_database_cache",
    "get_resource_database",
    "ensure_database_current",
    "restore_database",
    "sqlite_url",
    "upgrade_database",
]
