"""Centralised item database and filesystem crawler for tagged media folders."""

import hashlib
import json
import mimetypes
import os
import sqlite3
import stat
import subprocess
import unicodedata
from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple
from urllib.parse import unquote, urlsplit

from src.flowinone.config import DB_route_external
from src.flowinone.paths import data_dir, item_database_path
from .local_changes import validate_paths
from .paths import (
    DEFAULT_THUMBNAIL_ROUTE,
    DEFAULT_VIDEO_THUMBNAIL_ROUTE,
    _build_file_route,
    _build_image_url,
    _build_thumbnail_route,
    _build_video_url,
    _find_directory_thumbnail,
    _find_video_thumbnail,
    _is_image_file,
    _is_video_file,
    _normalize_slashes,
)


ITEM_DB_PATH = str(item_database_path())
THUMBNAIL_DIR = str(data_dir() / "thumbnails" / "items")


@dataclass
class ItemRecord:
    item_id: str
    name: str
    data_source: str
    item_type: str
    tags: List[str]
    relative_path: str
    absolute_path: str
    library_root: str
    ext: Optional[str]
    mime_type: Optional[str]
    size_bytes: Optional[int]
    is_archived: bool = False
    thumbnail_route: Optional[str] = None
    actors: Optional[List[str]] = None
    authors: Optional[List[str]] = None
    face_ids: Optional[List[str]] = None
    region: Optional[str] = None
    rating: Optional[float] = None
    is_censored: Optional[bool] = None


def _ensure_item_db() -> None:
    """Create the SQLite DB and base schema if missing."""
    os.makedirs(os.path.dirname(ITEM_DB_PATH), exist_ok=True)
    conn = sqlite3.connect(ITEM_DB_PATH)
    try:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS items (
                item_id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                data_source TEXT NOT NULL,
                item_type TEXT NOT NULL,
                tags TEXT NOT NULL,
                actors TEXT,
                authors TEXT,
                face_ids TEXT,
                is_archived INTEGER NOT NULL DEFAULT 0,
                thumbnail_route TEXT,
                region TEXT,
                rating REAL,
                is_censored INTEGER,
                relative_path TEXT NOT NULL,
                absolute_path TEXT NOT NULL,
                library_root TEXT NOT NULL,
                ext TEXT,
                mime_type TEXT,
                size_bytes INTEGER,
                created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        columns = {row[1] for row in conn.execute("PRAGMA table_info(items)")}
        for name, definition in (
            ("portable_uid", "TEXT"),
            ("content_fingerprint", "TEXT"),
            ("annotation", "TEXT"),
            ("source_url", "TEXT"),
            ("people_labels", "TEXT"),
            ("sidecar_updated_at", "TEXT"),
        ):
            if name not in columns:
                conn.execute(f"ALTER TABLE items ADD COLUMN {name} {definition}")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_items_portable_uid ON items(portable_uid)")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_items_fingerprint ON items(content_fingerprint)")
        conn.execute(
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_items_library_path
            ON items(library_root, relative_path)
            """
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_items_type ON items(item_type)"
        )
        conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_items_tags ON items(tags)"
        )
    finally:
        conn.commit()
        conn.close()


def _get_db_connection():
    _ensure_item_db()
    conn = sqlite3.connect(ITEM_DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def _indexed_cover_route(row):
    route = row["thumbnail_route"]
    if route in (None, '', DEFAULT_THUMBNAIL_ROUTE, DEFAULT_VIDEO_THUMBNAIL_ROUTE):
        return _build_thumbnail_route(row["absolute_path"], fallback_to_original=False)
    path = urlsplit(route).path
    if path.startswith("/static/"):
        return route
    prefix, _, file_path = path.lstrip("/").partition("/")
    filename = Path(unquote(file_path))
    if prefix == 'serve_image' and row['item_type'] == 'video':
        poster = filename if os.name == 'nt' else Path('/') / filename
        if not poster.is_file():
            return _build_thumbnail_route(row['absolute_path'])
    # Older folder and image rows can point to an original. Only a reference
    # known to be a separate thumbnail may serve the referenced image itself.
    saved_thumbnail = prefix == "serve_image" and (
        filename.stem.lower().endswith("_thumbnail")
        or row["item_type"] == "video"
        or (row["item_type"] == "image" and path != _build_file_route(row["absolute_path"], "external"))
        or filename.is_relative_to(Path(_normalize_slashes(THUMBNAIL_DIR).lstrip("/")))
    )
    if not (_is_image_file(filename) or _is_video_file(filename)):
        return DEFAULT_THUMBNAIL_ROUTE
    return _build_thumbnail_route(filename, fallback_to_original=saved_thumbnail)


def _folder_cover_owner(root, reference):
    """Resolve a stored original ref to an item-index key without touching the file."""
    if not reference or not reference.startswith(("/serve_image/", "/serve_thumbnail/")):
        return ""
    path = Path(unquote(urlsplit(reference).path.split("/", 2)[2]))
    if path.stem.lower().endswith("_thumbnail"):
        return ""
    if not path.is_absolute():
        path = Path(os.path.sep) / path
    return path.relative_to(root).as_posix() if path.is_relative_to(root) else ""


def fetch_folder_covers(base_dir: str, folders: Iterable[str], src: str) -> list[dict]:
    """Read cover candidates and their owning indexed media for visibility checks."""
    folders = dict.fromkeys(folders)
    if not folders:
        return []
    index = Path(ITEM_DB_PATH).absolute()
    root = os.path.abspath(base_dir)
    media = """
        SELECT item_id, item_type, relative_path, absolute_path, tags, thumbnail_route FROM items
        WHERE library_root = :root AND relative_path >= :start AND relative_path < :end
          AND item_type IN ('image', 'video')
    """
    covers = []
    try:
        with closing(sqlite3.connect(index.as_uri() + "?mode=ro", uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            for folder in folders:
                params = {
                    "root": root, "folder": folder, "default": DEFAULT_THUMBNAIL_ROUTE,
                    "video_default": DEFAULT_VIDEO_THUMBNAIL_ROUTE, "start": folder + "/", "end": folder + "0",
                }
                saved = conn.execute("""
                    SELECT thumbnail_route FROM items WHERE library_root=:root
                    AND relative_path=:folder AND item_type='folder'
                """, params).fetchone()
                reference = saved["thumbnail_route"] if saved else None
                owner = None
                if reference and reference.startswith(("/serve_image/", "/serve_thumbnail/")):
                    params.update(reference=reference, owner=_folder_cover_owner(root, reference))
                    owner = conn.execute(media + " AND relative_path=:owner", params).fetchone()
                    if owner is None:
                        owner = conn.execute(media + " AND thumbnail_route=:reference LIMIT 1", params).fetchone()
                params["used_item"] = owner["item_id"] if owner else None
                fallback = conn.execute(
                    media + """
                    AND item_id IS NOT :used_item
                    AND (COALESCE(thumbnail_route, '') = ''
                         OR thumbnail_route GLOB '/serve_image/*' OR thumbnail_route GLOB '/serve_thumbnail/*'
                         OR thumbnail_route GLOB '/static/*')
                    ORDER BY COALESCE(thumbnail_route, '') IN ('', :default, :video_default), relative_path LIMIT 1
                    """, params,
                ).fetchone()
                for row, route in ((owner, reference), (fallback, fallback["thumbnail_route"] if fallback else None)):
                    if row is None:
                        continue
                    url_builder = _build_video_url if row["item_type"] == "video" else _build_image_url
                    covers.append({
                        "cover_for": folder, "source_key": row["item_id"], "source_path": row["relative_path"],
                        "media_type": row["item_type"], "tags": _parse_json_list(row["tags"]),
                        "url": url_builder(row["relative_path"], src),
                        "thumbnail_route": _indexed_cover_route({**row, "thumbnail_route": route}),
                    })
    except sqlite3.DatabaseError:
        # The optional item index may not exist or be readable yet.
        return []
    return covers


def _clean_tag(tag_name: str) -> Optional[str]:
    cleaned = tag_name.lstrip("#").strip()
    return cleaned or None


def _extract_tags(tag_directory: str, base_dir: str) -> List[str]:
    """Extract stacked tags from base_dir up to the current tag directory."""
    relative = os.path.relpath(tag_directory, base_dir)
    parts = _normalize_slashes(relative).split("/")
    tags = []
    for part in parts:
        if part.startswith("#"):
            cleaned = _clean_tag(part)
            if cleaned:
                tags.append(cleaned)
    return tags


def _compute_item_id(library_root: str, relative_path: str) -> str:
    """Stable ID for an item, based on library root and relative path."""
    base = f"{os.path.abspath(library_root)}::{_normalize_slashes(relative_path)}"
    return hashlib.sha1(base.encode("utf-8", "ignore")).hexdigest()


def _detect_item_type(name: str, abs_path: str) -> str:
    if os.path.isdir(abs_path):
        return "folder"
    if _is_image_file(name):
        return "image"
    if _is_video_file(name):
        return "video"
    return "file"


def _build_item_record(
    entry_name: str,
    abs_path: str,
    relative_path: str,
    base_dir: str,
    tags: List[str],
) -> ItemRecord:
    ext = os.path.splitext(entry_name)[1].lstrip(".").lower() or None
    mime_type, _ = mimetypes.guess_type(entry_name)
    size_bytes = os.path.getsize(abs_path) if os.path.isfile(abs_path) else None
    return ItemRecord(
        item_id=_compute_item_id(base_dir, relative_path),
        name=entry_name,
        data_source="filesystem",
        item_type=_detect_item_type(entry_name, abs_path),
        tags=tags,
        relative_path=_normalize_slashes(relative_path),
        absolute_path=os.path.abspath(abs_path),
        library_root=os.path.abspath(base_dir),
        ext=ext,
        mime_type=mime_type,
        size_bytes=size_bytes,
    )


def iter_tagged_items(base_dir: str, *, subtree: str | None = None) -> Iterable[ItemRecord]:
    """Yield ItemRecord objects for every item found under tagged folders."""
    if not base_dir:
        raise FileNotFoundError("Base directory is not configured.")
    base_dir = os.path.abspath(base_dir)
    if not os.path.isdir(base_dir):
        raise FileNotFoundError(base_dir)

    def raise_walk_error(error):
        raise error

    for root, _, _ in os.walk(subtree or base_dir, onerror=raise_walk_error if subtree else None):
        if not os.path.basename(root).startswith("#"):
            continue

        tags = _extract_tags(root, base_dir)
        try:
            entries = os.listdir(root)
        except (FileNotFoundError, PermissionError):
            if subtree:
                raise
            continue

        for entry in entries:
            if entry.startswith(".") or entry.startswith("#"):
                continue
            abs_entry = os.path.join(root, entry)
            rel_entry = os.path.relpath(abs_entry, base_dir)
            yield _build_item_record(entry, abs_entry, rel_entry, base_dir, tags)


def iter_root_items(base_dir: str) -> Iterable[ItemRecord]:
    """Yield ItemRecord objects for items directly under the base directory."""
    if not base_dir:
        raise FileNotFoundError("Base directory is not configured.")
    base_dir = os.path.abspath(base_dir)
    if not os.path.isdir(base_dir):
        raise FileNotFoundError(base_dir)

    try:
        entries = os.listdir(base_dir)
    except (FileNotFoundError, PermissionError):
        return

    for entry in entries:
        if entry.startswith(".") or entry.startswith("#"):
            continue
        abs_entry = os.path.join(base_dir, entry)
        rel_entry = os.path.relpath(abs_entry, base_dir)
        yield _build_item_record(entry, abs_entry, rel_entry, base_dir, [])


def _serialise_optional_list(values: Optional[List[str]]) -> Optional[str]:
    if not values:
        return None
    return json.dumps(values, ensure_ascii=False)


def _parse_json_list(value: Optional[str]) -> List[str]:
    if not value:
        return []
    try:
        parsed = json.loads(value)
        return parsed if isinstance(parsed, list) else []
    except Exception:
        return []


def _get_video_duration_seconds(abs_video_path: str) -> Optional[float]:
    """Get video duration using ffprobe if available."""
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "format=duration",
        "-of",
        "default=noprint_wrappers=1:nokey=1",
        abs_video_path,
    ]
    try:
        output = subprocess.check_output(cmd, stderr=subprocess.DEVNULL, text=True, timeout=15).strip()
        return float(output)
    except Exception:
        return None


def _generate_video_thumbnail(abs_video_path: str) -> Optional[str]:
    """Generate a thumbnail for a video using the middle frame."""
    os.makedirs(THUMBNAIL_DIR, exist_ok=True)
    duration = _get_video_duration_seconds(abs_video_path)
    midpoint = max(duration / 2.0, 1.0) if duration else 1.0
    file_hash = hashlib.sha1(abs_video_path.encode("utf-8", "ignore")).hexdigest()
    output_path = os.path.abspath(os.path.join(THUMBNAIL_DIR, f"{file_hash}.jpg"))

    cmd = [
        "ffmpeg",
        "-y",
        "-v",
        "error",
        "-ss",
        str(midpoint),
        "-i",
        abs_video_path,
        "-vframes",
        "1",
        "-q:v",
        "2",
        output_path,
    ]
    try:
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        return _build_file_route(output_path, "external")
    except Exception:
        return None


def _resolve_thumbnail_route(item_type: str, abs_path: str) -> str:
    """Determine thumbnail route for the given item path."""
    if not os.path.exists(abs_path):
        return DEFAULT_THUMBNAIL_ROUTE

    if item_type == "folder":
        return _find_directory_thumbnail(abs_path, "external")

    if item_type == "image":
        return _build_file_route(abs_path, "external")

    if item_type == "video":
        generated = _generate_video_thumbnail(abs_path)
        if generated:
            return generated
        found = _find_video_thumbnail(abs_path, "external")
        return found or DEFAULT_VIDEO_THUMBNAIL_ROUTE

    return DEFAULT_THUMBNAIL_ROUTE


def _insert_item(conn, record):
    return conn.execute(
        """
        INSERT INTO items (
            item_id, name, data_source, item_type, tags,
            actors, authors, face_ids, is_archived, thumbnail_route,
            region, rating, is_censored, relative_path, absolute_path,
            library_root, ext, mime_type, size_bytes, updated_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
        ON CONFLICT(item_id) DO NOTHING
        """,
        (
            record.item_id,
            record.name,
            record.data_source,
            record.item_type,
            json.dumps(record.tags, ensure_ascii=False),
            _serialise_optional_list(record.actors),
            _serialise_optional_list(record.authors),
            _serialise_optional_list(record.face_ids),
            1 if record.is_archived else 0,
            record.thumbnail_route,
            record.region,
            record.rating,
            1 if record.is_censored else 0 if record.is_censored is not None else None,
            record.relative_path,
            record.absolute_path,
            record.library_root,
            record.ext,
            record.mime_type,
            record.size_bytes,
        ),
    )


def _refresh_item_fields(conn, previous, record):
    fields = ("item_type", "ext", "mime_type", "size_bytes")
    values = tuple(getattr(record, field) for field in fields)
    if values == tuple(previous[field] for field in fields):
        return 0
    return conn.execute("""
        UPDATE items SET item_type=?, ext=?, mime_type=?, size_bytes=?, updated_at=CURRENT_TIMESTAMP
        WHERE item_id=?
    """, (*values, previous["item_id"])).rowcount


def update_item_database(base_dir: Optional[str] = None, *, refresh_existing=False) -> Dict[str, object]:
    """Crawl tagged folders and persist new items into the central DB.

    Recovering missing events can also refresh filesystem attributes on existing
    entries. Personal metadata is preserved. Missing paths are cleaned up.
    """
    target_dir = os.path.abspath(base_dir or DB_route_external)
    inserted = 0
    updated = 0
    skipped = 0
    removed = 0
    errors: List[Tuple[str, str]] = []

    with _get_db_connection() as conn:
        conn.execute("BEGIN IMMEDIATE")
        records = list(iter_root_items(target_dir)) + list(iter_tagged_items(target_dir))
        cur = conn.execute(
            "SELECT item_id, absolute_path, relative_path, item_type, ext, mime_type, size_bytes "
            "FROM items WHERE library_root = ?",
            (target_dir,),
        )
        before = {row["relative_path"]: row for row in cur.fetchall()}
        missing_ids = [row["item_id"] for row in before.values() if not os.path.exists(row["absolute_path"])]
        if missing_ids:
            conn.executemany("DELETE FROM items WHERE item_id = ?", ((item_id,) for item_id in missing_ids))
            removed = len(missing_ids)

        for record in records:
            try:
                previous = before.get(record.relative_path)
                if refresh_existing and previous:
                    did_update = _refresh_item_fields(conn, previous, record)
                    updated += did_update
                    skipped += not did_update
                    continue
                cur = _insert_item(conn, record)
                inserted += 1 if cur.rowcount == 1 else 0
                skipped += 0 if cur.rowcount == 1 else 1
            except sqlite3.DatabaseError as exc:  # pragma: no cover - defensive
                errors.append((record.relative_path, str(exc)))
        conn.commit()

    return {
        "base_dir": target_dir,
        "seen": len(records),
        "inserted": inserted,
        "updated": updated,
        "skipped": skipped,
        "removed": removed,
        "errors": errors,
        "db_path": os.path.abspath(ITEM_DB_PATH),
    }


def _scoped_items(conn, root, paths):
    rows = {}
    for path, recursive in paths.items():
        select = "SELECT * FROM items WHERE library_root = ? AND "
        query = select + "relative_path = ?"
        params = (root, path)
        if recursive:
            # The descendants of "name" lie between "name/" and "name0" in BINARY order.
            query += " UNION ALL " + select + "relative_path >= ? AND relative_path < ?"
            params += (root, path + "/", path + "0")
        for row in conn.execute(query, params):
            rows[row["relative_path"]] = row
    return rows


def _stat_if_present(path):
    try:
        return os.stat(path)
    except (FileNotFoundError, NotADirectoryError):
        return None


def _changed_records(root, paths):
    for relative, recursive in paths.items():
        filename = os.path.join(root, relative)
        info = _stat_if_present(filename)
        if info is None:
            continue
        parent, name = os.path.split(filename)
        if not name.startswith((".", "#")) and (parent == root or os.path.basename(parent).startswith("#")):
            yield _build_item_record(name, filename, relative, root, _extract_tags(parent, root))
        if recursive and stat.S_ISDIR(info.st_mode) and not os.path.islink(filename):
            yield from iter_tagged_items(root, subtree=filename)


def _missing_aliases(root, paths):
    """Distinguish old and new spellings on case-insensitive macOS volumes."""
    aliases = defaultdict(list)
    for path in paths:
        aliases[unicodedata.normalize("NFC", path).casefold()].append(path)
    directories = {}
    absent = {}
    for variants in aliases.values():
        if len(variants) < 2:
            continue
        for path in variants:
            directory, name = os.path.split(os.path.join(root, path))
            if directory not in directories:
                try:
                    directories[directory] = set(os.listdir(directory))
                except (FileNotFoundError, NotADirectoryError):
                    directories[directory] = set()
            if name not in directories[directory]:
                absent[path] = paths[path]
    return absent


def update_item_paths(root: str, paths: dict[str, bool]) -> dict:
    """Apply filesystem changes only within the supplied paths and subtrees."""
    paths = validate_paths(paths)
    root_stat = os.stat(root)
    if not stat.S_ISDIR(root_stat.st_mode):
        raise NotADirectoryError(root)
    root_real = os.path.realpath(root)
    for path in paths:
        parent = os.path.dirname(os.path.join(root, path))
        if os.path.commonpath((root_real, os.path.realpath(parent))) != root_real:
            raise ValueError(f"Local change path is outside the indexed root: {path!r}")

    with closing(_get_db_connection()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        before = _scoped_items(conn, root, paths)
        aliases = _missing_aliases(root, paths)
        present = {path: recursive for path, recursive in paths.items() if path not in aliases}
        records = {record.relative_path: record for record in _changed_records(root, present)}
        missing_ids = [
            row["item_id"] for path, row in before.items()
            if path not in records and (
                any(path == old or recursive and path.startswith(old + "/") for old, recursive in aliases.items())
                or _stat_if_present(row["absolute_path"]) is None
            )
        ]
        current_root = os.stat(root)
        if (current_root.st_dev, current_root.st_ino) != (root_stat.st_dev, root_stat.st_ino):
            raise OSError("The Local root changed during indexing")
        conn.executemany("DELETE FROM items WHERE item_id = ?", ((item_id,) for item_id in missing_ids))
        inserted = updated = 0
        for path, record in records.items():
            previous = before.get(path)
            if previous is None:
                inserted += _insert_item(conn, record).rowcount
                continue
            updated += _refresh_item_fields(conn, previous, record)
    return {"base_dir": root, "seen": len(records), "inserted": inserted, "updated": updated,
            "skipped": len(records) - inserted - updated, "removed": len(missing_ids), "errors": [],
            "db_path": ITEM_DB_PATH, "incremental": True}


def read_item_changes(root: str, paths: dict[str, bool], previous_keys: set[str]) -> tuple[list[dict], set[str]]:
    """Read the scoped projection and locate old keys still indexed elsewhere."""
    with closing(_get_db_connection()) as conn, conn:
        conn.execute("BEGIN")
        rows = [row for row in _scoped_items(conn, root, paths).values() if row["item_type"] in {"image", "video"}]
        known_keys = {row["item_id"] for row in rows}
        remaining = sorted(previous_keys - known_keys)
        for offset in range(0, len(remaining), 800):
            batch = remaining[offset:offset + 800]
            placeholders = ",".join("?" for _ in batch)
            known_keys.update(row[0] for row in conn.execute(
                f"SELECT item_id FROM items WHERE item_id IN ({placeholders}) AND item_type IN ('image','video')", batch,
            ))
    return _serialize_items(rows), known_keys


def update_missing_thumbnails(base_dir: Optional[str] = None, force: bool = False) -> Dict[str, object]:
    """Populate thumbnail_route for items. Set force=True to rewrite all."""
    target_dir = os.path.abspath(base_dir or DB_route_external) if (base_dir or DB_route_external) else None

    with _get_db_connection() as conn:
        if force:
            sql = "SELECT item_id, item_type, absolute_path, thumbnail_route FROM items"
            params: Tuple = ()
            if target_dir:
                sql += " WHERE library_root = ?"
                params = (target_dir,)
            cur = conn.execute(sql, params)
        else:
            if target_dir:
                cur = conn.execute(
                    "SELECT item_id, item_type, absolute_path, thumbnail_route FROM items WHERE (thumbnail_route IS NULL OR thumbnail_route = '') AND library_root = ?",
                    (target_dir,),
                )
            else:
                cur = conn.execute(
                    "SELECT item_id, item_type, absolute_path, thumbnail_route FROM items WHERE thumbnail_route IS NULL OR thumbnail_route = ''"
                )
        rows = cur.fetchall()

        updated = 0
        errors: List[Tuple[str, str]] = []

        for row in rows:
            try:
                route = _resolve_thumbnail_route(row["item_type"], row["absolute_path"])
                conn.execute(
                    "UPDATE items SET thumbnail_route = ?, updated_at = CURRENT_TIMESTAMP WHERE item_id = ?",
                    (route, row["item_id"]),
                )
                updated += 1
            except Exception as exc:  # pragma: no cover - defensive
                errors.append((row["absolute_path"], str(exc)))

        conn.commit()

    return {
        "base_dir": target_dir,
        "updated": updated,
        "pending": len(rows) - updated,
        "errors": errors,
        "db_path": os.path.abspath(ITEM_DB_PATH),
    }


def local_video_source_urls() -> list[tuple[str, str]]:
    """Read source URLs saved before the Catalog projected them."""
    index = Path(ITEM_DB_PATH).resolve()
    if not index.is_file():
        return []
    try:
        with closing(sqlite3.connect(index.as_uri() + '?mode=ro', uri=True)) as conn:
            return conn.execute("SELECT item_id,source_url FROM items WHERE item_type='video' AND source_url<>''").fetchall()
    except sqlite3.OperationalError:
        # The local index may be unavailable or predate the sidecar source_url column.
        return []


def fetch_items(limit: int = 500, offset: int = 0) -> Dict[str, object]:
    """Fetch items from the DB for debugging/inspection."""
    limit = max(1, min(limit, 1000))
    offset = max(0, offset)
    with _get_db_connection() as conn:
        cur = conn.execute(
            "SELECT COUNT(*) FROM items"
        )
        total = cur.fetchone()[0]

        cur = conn.execute(
            """
            SELECT item_id, name, item_type, tags, thumbnail_route,
                   relative_path, absolute_path, library_root, ext,
                   mime_type, size_bytes, data_source, is_archived,
                   region, rating, is_censored, actors, authors, face_ids,
                   updated_at, portable_uid, content_fingerprint, annotation,
                   source_url, people_labels, sidecar_updated_at
            FROM items
            ORDER BY updated_at DESC
            LIMIT ? OFFSET ?
            """,
            (limit, offset),
        )
        rows = cur.fetchall()

    return {
        "total": total,
        "limit": limit,
        "offset": offset,
        "items": _serialize_items(rows),
        "db_path": os.path.abspath(ITEM_DB_PATH),
    }


def _serialize_items(rows):
    items = []
    for row in rows:
        items.append({
            "item_id": row["item_id"],
            "name": row["name"],
            "item_type": row["item_type"],
            "tags": _parse_json_list(row["tags"]),
            "thumbnail_route": row["thumbnail_route"],
            "relative_path": row["relative_path"],
            "absolute_path": row["absolute_path"],
            "library_root": row["library_root"],
            "ext": row["ext"],
            "mime_type": row["mime_type"],
            "size_bytes": row["size_bytes"],
            "data_source": row["data_source"],
            "is_archived": bool(row["is_archived"]),
            "region": row["region"],
            "rating": row["rating"],
            "is_censored": None if row["is_censored"] is None else bool(row["is_censored"]),
            "actors": _parse_json_list(row["actors"]),
            "authors": _parse_json_list(row["authors"]),
            "face_ids": _parse_json_list(row["face_ids"]),
            "updated_at": row["updated_at"],
            "portable_uid": row["portable_uid"],
            "content_fingerprint": row["content_fingerprint"],
            "annotation": row["annotation"],
            "source_url": row["source_url"],
            "people_labels": _parse_json_list(row["people_labels"]),
            "sidecar_updated_at": row["sidecar_updated_at"],
        })
    return items


def fetch_item_paths(item_ids: Iterable[str]) -> Dict[str, Dict[str, object]]:
    """Return the local paths needed by renderer-owned background analyzers.

    The item database is the authority for local file locations.  Keeping this
    narrow lookup here avoids teaching Catalog code about the item DB schema or
    reconstructing absolute paths from a browser route.
    """
    selected = tuple(dict.fromkeys(str(item_id) for item_id in item_ids if item_id))
    if not selected:
        return {}
    result: Dict[str, Dict[str, object]] = {}
    with _get_db_connection() as conn:
        for offset in range(0, len(selected), 800):
            batch = selected[offset:offset + 800]
            placeholders = ",".join("?" for _ in batch)
            rows = conn.execute(
                f"""
                SELECT item_id,absolute_path,item_type,size_bytes,updated_at
                FROM items
                WHERE item_id IN ({placeholders})
                """,
                batch,
            ).fetchall()
            for row in rows:
                result[str(row["item_id"])] = {
                    "absolute_path": str(row["absolute_path"] or ""),
                    "item_type": str(row["item_type"] or ""),
                    "size_bytes": row["size_bytes"],
                    "updated_at": row["updated_at"],
                }
    return result


def clear_thumbnails(base_dir: Optional[str] = None) -> Dict[str, object]:
    """Clear thumbnail_route for items (optionally scoped to a library root)."""
    target_dir = os.path.abspath(base_dir) if base_dir else None
    with _get_db_connection() as conn:
        if target_dir:
            cur = conn.execute(
                "UPDATE items SET thumbnail_route = NULL, updated_at = CURRENT_TIMESTAMP WHERE library_root = ?",
                (target_dir,),
            )
        else:
            cur = conn.execute(
                "UPDATE items SET thumbnail_route = NULL, updated_at = CURRENT_TIMESTAMP"
            )
        affected = cur.rowcount
        conn.commit()

    return {
        "base_dir": target_dir,
        "cleared": affected,
        "db_path": os.path.abspath(ITEM_DB_PATH),
    }


__all__ = [
    "ItemRecord",
    "ITEM_DB_PATH",
    "iter_tagged_items",
    "iter_root_items",
    "update_item_database",
    "update_missing_thumbnails",
    "fetch_items",
    "fetch_item_paths",
]
