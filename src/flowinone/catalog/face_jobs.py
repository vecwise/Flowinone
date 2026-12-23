"""Opt-in incremental scans run on the same worker and file lock as analysis."""
import os
from pathlib import Path
import shutil

from src.flowinone.identifiers import utc_now_text
from src.flowinone.resource_library.jobs import JobQueue


def model_directory():
    """Resolve local weights for both the worker and on-demand analysis."""
    configured = os.environ.get('FLOWINONE_FACE_MODEL_DIR')
    if configured:
        return Path(configured).expanduser()
    default = Path.home() / '.insightface/models/buffalo_l'
    companion = Path(__file__).resolve().parents[4] / 'EAGLE資料處理/work/face_models/buffalo_l'
    return companion if not default.exists() and companion.is_dir() else default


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
            # Only manual refreshes bring a delayed retry forward.
            if only and any(j['status']=='retry' for j in jobs):
                now = utc_now_text()
                with db.write_transaction() as conn:
                    for job in jobs:
                        conn.exec_driver_sql("""UPDATE processing_jobs SET run_after=?,updated_at=?
                            WHERE id=? AND status='retry' AND run_after>?""", (now,now,job['id'],now))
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
        directory = model_directory()
        ffmpeg = shutil.which('ffmpeg')
        if not ffmpeg:
            raise RuntimeError('請先安裝 FFmpeg。')
        stats = refresh(db, mode, directory, 2, ffmpeg, lambda *_: None, photos=None, expected_library=library)
        if stats['errors']:
            raise RuntimeError(f"有 {stats['errors']} 件作品無法分析。")
        from .album_worker import update
        stats['albums'] = update(db,mode,library)
        return stats
