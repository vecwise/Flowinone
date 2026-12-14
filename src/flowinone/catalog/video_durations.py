"""Fill Catalog video lengths from source files without probing during browsing."""

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from itertools import islice
import json
from math import isfinite
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from sqlalchemy import text

from src.file_handler import AccessDenied, ExternalServiceError, FolderNotFound, MediaNotFound, get_video_details
from src.file_handler.eagle_integration import _find_eagle_media_file, get_eagle_catalog_source
from src.file_handler.item_db import _get_video_duration_seconds

from .browse import CatalogService
from .folders import local_root


def video_duration_label(seconds):
    if seconds is None or not isfinite(seconds) or seconds <= 0:
        return ''
    minutes, seconds = divmod(max(1, int(seconds)), 60)
    hours, minutes = divmod(minutes, 60)
    return f'{hours}:{minutes:02d}:{seconds:02d}' if hours else f'{minutes}:{seconds:02d}'


def save_durations(database, conn, durations):
    if not durations:
        return 0
    result = conn.execute(text('''UPDATE catalog_items SET duration_seconds=:duration
        WHERE id=:id AND item_type='video' AND is_deleted=0 AND duration_seconds IS NULL
          AND content_fingerprint IS :fingerprint'''), durations)
    if result.rowcount:
        CatalogService.mark_browse_data_changed(database, connection=conn)
    return result.rowcount


def _eagle_root(signature):
    if not signature:
        return None
    try:
        source = get_eagle_catalog_source()
    except ExternalServiceError:
        return None
    if source['path'] and sha256(source['identity'].encode()).hexdigest() == signature:
        return Path(source['path']).resolve() / 'images'
    return None


def _native_path(row, eagle_root):
    if row['source_kind'] == 'local':
        source = parse_qs(urlsplit(row['detail_uri'] or '').query).get('src', ['external'])[0]
        if source not in {'internal', 'external'}:
            return None
        for selected in (source, 'internal' if source == 'external' else 'external'):
            try:
                metadata, _ = get_video_details(row['source_path'], selected)
                path = (Path(metadata.filesystem_path) / metadata.name).resolve()
                root = local_root(selected)
                if root and path.is_relative_to(root):
                    return str(path)
            except (AccessDenied, FolderNotFound, MediaNotFound):
                continue
    elif eagle_root:
        key = row['source_key']
        if not key or Path(key).name != key or key in {'.', '..'}:
            return None
        directory = (eagle_root / f'{key}.info').resolve()
        if not directory.is_relative_to(eagle_root):
            return None
        try:
            path, _ = _find_eagle_media_file(directory, (), 'video', '')
            resolved = Path(path).resolve()
            return str(resolved) if resolved.is_relative_to(directory) else None
        except (MediaNotFound, OSError):
            return None
    return None


def backfill_video_durations(database, sources=('local', 'eagle'), workers=4):
    with database.engine.connect() as conn:
        signature = conn.execute(text("SELECT source_signature FROM catalog_sync_state WHERE source_kind='eagle'")).scalar()
        rows = conn.execute(text('''SELECT i.id,i.content_fingerprint,o.source_kind,o.source_key,o.source_path,o.detail_uri
            FROM catalog_items i JOIN catalog_origins o ON o.catalog_item_id=i.id
            WHERE i.item_type='video' AND i.is_deleted=0 AND i.duration_seconds IS NULL AND o.stale=0
              AND o.source_kind IN (SELECT value FROM json_each(:sources))
            ORDER BY i.id,o.source_kind'''), {'sources': json.dumps(sources)}).mappings().all()
    eagle_root = _eagle_root(signature) if 'eagle' in sources else None

    def probe(row):
        path = _native_path(row, eagle_root)
        value = _get_video_duration_seconds(path) if path else None
        if value is None or not isfinite(value) or value <= 0:
            return None
        return {'id': row['id'], 'fingerprint': row['content_fingerprint'], 'duration': value}

    updated = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        pending = iter(rows)
        while batch := list(islice(pending, 128)):
            durations = [value for value in pool.map(probe, batch) if value]
            if durations:
                with database.write_transaction() as conn:
                    updated += save_durations(database, conn, durations)
    return {'checked_origins': len(rows), 'updated_items': updated}
