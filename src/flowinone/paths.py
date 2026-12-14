"""Stable, environment-backed filesystem locations shared by Flowinone."""

from __future__ import annotations

import os
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[2]


def path_from_env(name: str, default: Path) -> Path:
    configured = os.environ.get(name, "").strip()
    return (Path(configured).expanduser() if configured else default).resolve()


def data_dir() -> Path:
    return path_from_env("FLOWINONE_DATA_DIR", PROJECT_ROOT / "data")


def item_database_path() -> Path:
    return path_from_env("FLOWINONE_ITEM_DB_PATH", data_dir() / "item_db.db")


def thumbnail_cache_database_path() -> Path:
    return path_from_env("FLOWINONE_THUMBNAIL_DB_PATH", data_dir() / "cache.db")


__all__ = [
    "PROJECT_ROOT",
    "data_dir",
    "path_from_env",
    "item_database_path",
    "thumbnail_cache_database_path",
]
