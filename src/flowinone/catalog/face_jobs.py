"""Opt-in incremental scans run on the same worker and file lock as analysis."""
import os
from pathlib import Path
import shutil

from src.flowinone.resource_library.jobs import JobQueue


def enabled(conn):
    return dict(conn.exec_driver_sql("""SELECT mode,library FROM face_auto_index
        WHERE library=(SELECT source_signature FROM catalog_sync_state WHERE source_kind='eagle')""").all())


def enqueue(db, only=None):
    with db.engine.connect() as conn:
        modes = enabled(conn)
    if not modes:
        return
    queue = JobQueue(db)
    active = queue.list_active('catalog_face_index')
    for mode, library in modes.items():
        if only is None or mode == only:
            payload = dict(mode=mode, library=library)
            jobs = [j for j in active if j['payload'] == payload]
            if any(j['status'] in ('pending', 'retry') for j in jobs):
                continue
            # A sync during a long scan needs a second pass over the new inputs.
            slot = next(n for n in range(len(jobs)+1)
                        if all(j['input_hash'] != f'{mode}-{library[:16]}-{n}' for j in jobs))
            queue.queue('catalog_face_index', resource_id=None, priority=80,
                        payload=payload, input_hash=f'{mode}-{library[:16]}-{slot}', force=True)


def run(db, mode, library):
    from filelock import FileLock
    from .face_index import refresh

    with FileLock(str(db.path) + '.faces.lock'):
        with db.engine.connect() as conn:
            if enabled(conn).get(mode) != library:
                return
        directory = os.environ.get('FLOWINONE_FACE_MODEL_DIR') or Path.home() / '.insightface/models/buffalo_l'
        ffmpeg = shutil.which('ffmpeg')
        if not ffmpeg:
            raise RuntimeError('請先安裝 FFmpeg。')
        stats = refresh(db, mode, directory, 2, ffmpeg, lambda *_: None, photos=None, expected_library=library)
        if stats['errors']:
            raise RuntimeError(f"有 {stats['errors']} 件作品無法分析。")
