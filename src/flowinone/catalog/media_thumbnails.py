"""Generate cached covers for local and Eagle media."""

from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
from stat import S_ISREG
import subprocess
from tempfile import NamedTemporaryFile
from threading import BoundedSemaphore

from PIL import Image, ImageOps

from src.file_handler.paths import IMAGE_EXTENSIONS
from src.file_handler.thumbnails.images import MAX_IMAGE_EDGE, WEBP_QUALITY
from src.flowinone.paths import data_dir
from src.flowinone.identifiers import new_id, utc_now_text

JOB_TYPE = 'catalog_image_thumbnail'
COVER_ORIGINAL_MAX_BYTES = 256 * 1024
COVER_ORIGINAL_MAX_EDGE = 1600
_video_cover_slots = BoundedSemaphore(2)


def image_fingerprint(source: Path) -> str | None:
    try:
        stat = source.stat()
    except OSError:
        return None
    if not S_ISREG(stat.st_mode):
        return None
    return sha256(f'1:{stat.st_dev}:{stat.st_ino}:{stat.st_mtime_ns}:{stat.st_size}'.encode()).hexdigest()[:24]


def _source_key(source):
    return sha256(os.fsencode(source)).hexdigest()


def generated_image_cover(source, fingerprint):
    key = _source_key(source)
    return data_dir() / 'thumbnails' / 'items' / 'images' / key[:2] / f'{key}-{fingerprint}.webp'


def is_small_cover_original(source: Path) -> bool:
    """Check the file size and image header without decoding pixels."""
    try:
        if source.stat().st_size > COVER_ORIGINAL_MAX_BYTES:
            return False
        with Image.open(source) as image:
            return max(image.size) <= COVER_ORIGINAL_MAX_EDGE
    except (OSError, ValueError, Image.DecompressionBombError):
        return False


def request_image_cover(database, source, root, fingerprint) -> bool:
    """Report whether the cover can still be generated for this version."""
    payload = json.dumps({'source': str(source), 'root': str(root), 'fingerprint': fingerprint})
    values = {'id': new_id(), 'key': f'global:{JOB_TYPE}:{_source_key(source)}', 'type': JOB_TYPE,
              'payload': payload, 'fingerprint': fingerprint, 'now': utc_now_text()}
    try:
        # File requests may arrive in bursts. SQLite coordinates concurrent
        # enqueues while media responses stay independent of a busy writer.
        with closing(sqlite3.connect(database.path, timeout=0)) as conn, conn:
            existing = conn.execute(
                'SELECT status,input_hash FROM processing_jobs WHERE job_key=:key', values,
            ).fetchone()
            if existing:
                status, input_hash = existing
                if status == 'running' or (input_hash == fingerprint and status != 'complete'):
                    return status != 'failed'
            conn.execute('''
                INSERT INTO processing_jobs(
                    id,job_key,job_type,status,priority,attempts,max_attempts,payload_json,
                    input_hash,run_after,created_at,updated_at
                )
                SELECT :id,:key,:type,'pending',90,0,2,:payload,:fingerprint,:now,:now,:now
                WHERE NOT EXISTS (
                    SELECT 1 FROM processing_jobs
                    WHERE job_type=:type AND status IN ('pending','retry','running') LIMIT 1 OFFSET 127
                )
                ON CONFLICT(job_key) DO UPDATE SET
                    status='pending',attempts=0,payload_json=excluded.payload_json,input_hash=excluded.input_hash,
                    run_after=excluded.run_after,updated_at=excluded.updated_at,
                    lease_owner=NULL,lease_expires_at=NULL,started_at=NULL,finished_at=NULL,error_message=NULL
                WHERE processing_jobs.status!='running'
                  AND (processing_jobs.input_hash!=excluded.input_hash OR processing_jobs.status='complete')
            ''', values)
    except sqlite3.OperationalError:
        # The next check can enqueue it after the writer is available.
        return True
    return True


def generate_image_cover(payload):
    source = Path(payload['source'])
    root = Path(payload['root'])
    if (not source.is_absolute() or not root.is_absolute() or source.resolve() != source
            or root.resolve() != root or not source.is_relative_to(root)
            or source.suffix.lower().lstrip('.') not in IMAGE_EXTENSIONS):
        return
    fingerprint = payload['fingerprint']
    if image_fingerprint(source) != fingerprint:
        return
    target = generated_image_cover(source, fingerprint)
    if target.is_file():
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=target.parent, suffix='.webp', delete=False) as handle:
        temporary = Path(handle.name)
    try:
        with Image.open(source) as image:
            if image.width * image.height > 48_000_000:
                raise ValueError('Image is too large for background cover generation')
            image.draft('RGB', (MAX_IMAGE_EDGE, MAX_IMAGE_EDGE))
            image.thumbnail((MAX_IMAGE_EDGE, MAX_IMAGE_EDGE), Image.Resampling.LANCZOS)
            image = ImageOps.exif_transpose(image)
            if image.mode not in ('RGB', 'RGBA'):
                image = image.convert('RGBA' if 'transparency' in image.info or 'A' in image.getbands() else 'RGB')
            image.save(temporary, format='WEBP', quality=WEBP_QUALITY, method=4)
        if image_fingerprint(source) != fingerprint:
            return
        os.replace(temporary, target)
        for old in target.parent.glob(f'{_source_key(source)}-*.webp'):
            if old != target:
                old.unlink(missing_ok=True)
    finally:
        temporary.unlink(missing_ok=True)


def video_cover(source: Path, cache_root: Path) -> Path | None:
    fingerprint = image_fingerprint(source)
    if not fingerprint:
        return None
    key = _source_key(source)
    target = cache_root / 'videos' / key[:2] / f'{key}-{fingerprint}.jpg'
    if not target.resolve().is_relative_to(cache_root):
        return None
    if target.is_file():
        return target
    # Bound the number of concurrent decoders during a cold Gallery load.
    with _video_cover_slots:
        if target.is_file():
            return target
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            with NamedTemporaryFile(dir=target.parent, suffix='.jpg', delete=False) as handle:
                temporary = Path(handle.name)
            try:
                subprocess.run([
                    'ffmpeg', '-nostdin', '-v', 'error', '-y', '-threads', '1',
                    '-protocol_whitelist', 'file', '-i', str(source),
                    '-map', '0:V:0', '-frames:v', '1', '-an', '-vf',
                    f'scale=w=min(iw\\,{MAX_IMAGE_EDGE}):h=min(ih\\,{MAX_IMAGE_EDGE}):force_original_aspect_ratio=decrease',
                    '-filter_threads', '1', '-threads', '1', '-q:v', '3', str(temporary),
                ], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=4)
                if not temporary.stat().st_size or image_fingerprint(source) != fingerprint:
                    return None
                os.replace(temporary, target)
            finally:
                temporary.unlink(missing_ok=True)
        except (OSError, subprocess.SubprocessError):
            return None
        return target
