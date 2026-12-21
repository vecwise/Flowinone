"""Build album face profiles from the pinned Eagle library, using local files only."""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass
from hashlib import sha256
from itertools import islice
import json
from pathlib import Path
import re
import sqlite3

from PIL import Image
from sqlalchemy import text

from src.allinone_core.vision.albums import pick_representatives, primary_review
from src.file_handler.paths import IMAGE_EXTENSIONS

from .album_face_model import BuffaloFaceModels, cluster_faces
from .eagle_library import EagleLibraryService


DEFAULT_SAMPLES = 10
PROFILE_VERSION = 3
EAGLE_ID = re.compile(r'[A-Za-z0-9]+')


@dataclass(frozen=True)
class Profile:
    scanned: int
    usable: int
    dominant: int
    errors: int
    status: str
    fingerprints: tuple[str, ...]
    representatives: tuple[tuple[str, object], ...]
    portrait: tuple | None = None


def snapshot(database, conn):
    primary = EagleLibraryService(database).primary(conn)
    indexed = conn.execute(text(
        "SELECT source_signature FROM catalog_sync_state WHERE source_kind='eagle'"
    )).scalar()
    if not primary or not primary.get('path') or not indexed or indexed != primary.get('signature'):
        raise ValueError('請先設定並同步 Flowinone 的主要 Eagle 資源庫。')
    root = Path(primary['path']).resolve(strict=True)
    images = (root / 'images').resolve(strict=True)
    if not images.is_dir() or images.parent != root:
        raise ValueError('無法確認主要 Eagle 資源庫的原圖位置。')
    albums = {album_id: [] for album_id in conn.execute(text("""
        SELECT i.id FROM catalog_items i JOIN catalog_origins o ON i.id=o.catalog_item_id
        WHERE i.is_deleted=0 AND i.item_type='album' AND o.source_kind='eagle' AND o.stale=0
        AND o.source_key LIKE :folder_prefix
    """), {'folder_prefix': f'folder:{indexed}:%'}).scalars()}
    rows = conn.execute(text("""
        SELECT m.album_id, o.source_key, json_extract(o.metadata_json,'$.ext'),
               json_extract(o.metadata_json,'$.source_fingerprint')
        FROM catalog_album_members m
        JOIN catalog_items a ON a.id=m.album_id AND a.is_deleted=0 AND a.item_type='album'
        JOIN catalog_items i ON i.id=m.member_id
        JOIN catalog_origins o ON o.catalog_item_id=i.id
        WHERE i.is_deleted=0 AND i.item_type='image' AND o.source_kind='eagle' AND o.stale=0
        ORDER BY m.album_id, o.source_key
    """))
    for album_id, photo_id, extension, version in rows:
        if album_id in albums and (extension or '').lower() in IMAGE_EXTENSIONS:
            albums[album_id].append((photo_id, extension, version))
    return indexed, images, albums


def _original(images, photo_id, extension):
    if not EAGLE_ID.fullmatch(photo_id) or not extension or not extension.isalnum():
        raise ValueError('Eagle 圖片識別或副檔名不正確。')
    directory = images / f'{photo_id}.info'
    if directory.is_symlink():
        raise ValueError('Eagle 圖片目錄是符號連結。')
    paths = [path for path in directory.iterdir() if path.suffix.lower() == f'.{extension.lower()}'
             and not path.stem.lower().endswith('_thumbnail') and not path.is_symlink() and path.is_file()]
    if len(paths) != 1:
        raise ValueError('找不到唯一的 Eagle 原圖。')
    return paths[0]


def _sample(photos, limit):
    if not limit or len(photos) <= limit:
        return photos
    return [photos[round(j * (len(photos) - 1) / (limit - 1))] for j in range(limit)]


def _representatives(faces, fingerprints):
    selected = pick_representatives(faces, quality=lambda face: face.quality)
    return tuple((fingerprints[face.photo_id], face.embedding) for face in selected)


def _profile(images, photos, models):
    faces, fingerprints, seen, errors = [], {}, set(), 0
    for photo_id, extension, _ in photos:
        try:
            data = _original(images, photo_id, extension).read_bytes()
            digest = sha256(data).hexdigest()
            if digest not in seen:
                faces.extend(models.analyze(photo_id, data))
                seen.add(digest)
            fingerprints[photo_id] = digest
        except (OSError, ValueError, RuntimeError, Image.DecompressionBombError, models.cv.error):
            errors += 1
    groups = cluster_faces(faces)
    usable = len({face.photo_id for face in faces})
    primary = groups[0] if groups else []
    dominant = len(primary)
    second = len(groups[1]) if len(groups) > 1 else 0
    if not usable:
        status = 'unreadable' if photos and errors == len(photos) else 'no_face'
    elif primary_review(dominant, second, usable):
        status = 'uncertain'
    else:
        status = 'ready'
    reps = _representatives(primary, fingerprints) if status == 'ready' else ()
    per_photo = Counter(f.photo_id for f in faces)
    best = max((f for f in (primary or faces) if per_photo[f.photo_id] == 1 and getattr(f, 'frame', None)),
               key=lambda f: f.quality, default=None)
    portrait = (best.photo_id, float(best.quality), *best.frame) if best else None
    return Profile(len(photos), usable, dominant, errors, status, tuple(sorted(seen)), reps, portrait)


def _save_profile(profile):
    return json.dumps([profile.scanned, profile.usable, profile.dominant, profile.errors, profile.status,
                       profile.fingerprints, [(digest, vector.tolist()) for digest, vector in profile.representatives], profile.portrait])


def _load_profile(raw):
    import numpy as np

    scanned, usable, dominant, errors, status, fingerprints, reps, portrait = json.loads(raw)
    return Profile(scanned, usable, dominant, errors, status, tuple(fingerprints),
                   tuple((digest, np.asarray(vector, dtype=np.float32)) for digest, vector in reps),
                   tuple(portrait) if portrait else None)


def collect(snapshot_data, model_dir, samples, workers, progress, *, checkpoint):
    """Resume a stopped scan against the same indexed photo revisions."""
    _, images, albums = snapshot_data
    checkpoint.touch(mode=0o600, exist_ok=True)
    profiles, pending = {}, []
    with closing(sqlite3.connect(checkpoint)) as conn:
        conn.execute("CREATE TABLE IF NOT EXISTS profile (id TEXT PRIMARY KEY, revision TEXT, data TEXT)")
        cached = {row[0]: row[1:] for row in conn.execute("SELECT id, revision, data FROM profile")}
        for album_id, photos in sorted(albums.items()):
            selected = _sample(photos, samples)
            revision = sha256(json.dumps([PROFILE_VERSION, selected]).encode()).hexdigest()
            cache = cached.get(album_id)
            if cache and cache[0] == revision:
                profiles[album_id] = _load_profile(cache[1])
            else:
                pending.append((album_id, revision, selected))
        progress(len(profiles), len(albums))
        if not pending:
            return profiles
        models = BuffaloFaceModels(model_dir, threads=max(1, min(4, 6 // workers)))

        def process(task):
            album_id, revision, photos = task
            return album_id, revision, _profile(images, photos, models)

        with ThreadPoolExecutor(max_workers=workers) as pool:
            tasks = iter(pending)
            while batch := tuple(islice(tasks, 20)):
                rows = list(pool.map(process, batch))
                conn.executemany("INSERT OR REPLACE INTO profile VALUES(?,?,?)",
                                 [(key, revision, _save_profile(value)) for key, revision, value in rows])
                conn.commit()
                profiles.update((key, value) for key, _, value in rows)
                progress(len(profiles), len(albums))
    return profiles
