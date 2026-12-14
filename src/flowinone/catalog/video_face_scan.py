"""Decode Eagle originals and extract face observations for an offline scan."""

from bisect import bisect_right
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path
import re
import sqlite3
import subprocess
import zlib

import cv2
import numpy as np
from sqlalchemy import text

from src.file_handler.paths import VIDEO_EXTENSIONS

from .album_face_model import BuffaloFaceModels
from .eagle_library import EagleLibraryService
from .video_face_candidates import SOURCE_REVISION


SAMPLE_FPS = 4
SCENE_THRESHOLD = 10
MIN_FACE_EDGE = 36
DEFAULT_WINDOW_SECONDS = 8
CACHE_VERSION = 1
EAGLE_KEY = re.compile(r'[A-Za-z0-9]+')


@dataclass(frozen=True)
class VideoInput:
    id: str
    key: str
    revision: str
    path: Path
    size: int
    mtime: int
    duration: float
    windows: tuple[tuple[float, float], ...]
    source_url: str


@dataclass(frozen=True)
class Observation:
    video: str
    window: int
    frame: int
    shot: int
    time: float
    box: tuple[int, int, int, int]
    vector: np.ndarray
    quality: float
    digest: str

    @property
    def frame_key(self):
        return self.video, self.window, self.frame


@dataclass(frozen=True)
class VideoScan:
    frames: int
    observations: tuple[Observation, ...]


def selection_from_report(path):
    raw = json.loads(path.read_text(encoding='utf-8'))
    choices = {}
    for row in raw['videos']:
        key = row['eagle_id']
        if key in choices:
            raise ValueError('掃描清單包含重複的 Eagle 影片 ID。')
        choices[key] = tuple((float(window[0]), float(window[1])) for window in row['windows'])
        if not choices[key]:
            raise ValueError('掃描清單中的影片缺少取樣時段。')
    return choices


def _default_windows(duration):
    width = min(DEFAULT_WINDOW_SECONDS, duration / 4)
    return tuple((max(0, min(duration - width, duration * center - width / 2)), width)
                 for center in (.16, .48, .80))


def indexed_root(database, conn):
    primary = EagleLibraryService(database).primary(conn)
    indexed = conn.execute(text(
        "SELECT source_signature FROM catalog_sync_state WHERE source_kind='eagle'"
    )).scalar()
    if not primary or not primary.get('path') or not indexed or indexed != primary.get('signature'):
        raise ValueError('請先在 Flowinone 設定並同步主要 Eagle 資源庫。')
    root = Path(primary['path']).resolve(strict=True)
    images = (root / 'images').resolve(strict=True)
    if not images.is_dir() or images.parent != root:
        raise ValueError('無法確認主要 Eagle 資源庫的原檔位置。')
    if database.path.is_relative_to(root):
        raise ValueError('Flowinone 的索引必須位於 Eagle 資源庫外。')
    return indexed, images


def _original(images, key, extension):
    directory = images / f'{key}.info'
    if not directory.is_dir() or directory.is_symlink():
        raise ValueError(f'Eagle 影片 {key} 的原檔目錄無法讀取。')
    extensions = {extension.lower()} if extension else VIDEO_EXTENSIONS
    originals = [p for p in directory.iterdir() if p.suffix.lower().removeprefix('.') in extensions
                 and p.suffix.lower().removeprefix('.') in VIDEO_EXTENSIONS
                 and not p.stem.lower().endswith('_thumbnail') and not p.is_symlink() and p.is_file()]
    if len(originals) != 1:
        raise ValueError(f'找不到唯一可讀的 Eagle 影片原檔（{key}）。')
    return originals[0]


def snapshot(database, conn, choices):
    if not choices or not all(isinstance(key, str) and EAGLE_KEY.fullmatch(key) for key in choices):
        raise ValueError('請指定有效的 Eagle 影片 ID。')
    signature, images = indexed_root(database, conn)
    rows = conn.execute(text(f"""SELECT i.id,o.source_key,{SOURCE_REVISION} AS revision,
            i.duration_seconds,json_extract(o.metadata_json,'$.ext') AS extension,
            COALESCE(NULLIF(o.original_url,''),i.original_url,'') AS source_url
        FROM catalog_items i JOIN catalog_origins o ON o.catalog_item_id=i.id
        WHERE i.is_deleted=0 AND i.item_type='video' AND o.source_kind='eagle' AND o.stale=0
          AND o.source_key IN (SELECT value FROM json_each(:keys))
        ORDER BY i.id,o.source_key"""), {'keys': json.dumps(sorted(choices))}).mappings()
    videos = []
    for row in rows:
        key = row['source_key']
        duration = row['duration_seconds']
        if not duration or not isfinite(duration) or duration <= 0:
            raise ValueError(f'Eagle 影片 {key} 缺少片長，請先更新 Flowinone 的影片長度索引。')
        windows = choices[key] or _default_windows(duration)
        if any(not (isfinite(start) and isfinite(width) and start >= 0 and width > 0
                    and start + width <= duration + .05) for start, width in windows):
            raise ValueError(f'Eagle 影片 {key} 的取樣時段超出片長。')
        path = _original(images, key, row['extension'])
        file = path.stat()
        videos.append(VideoInput(row['id'], key, row['revision'], path, file.st_size,
                                 file.st_mtime_ns, duration, windows, row['source_url']))
    if {v.key for v in videos} != set(choices):
        raise ValueError('至少一部影片已移除，或未出現在主要 Eagle 索引。')
    if len({v.id for v in videos}) != len(videos):
        raise ValueError('掃描清單中的 Eagle 原檔對應到同一個 Flowinone 影片。')
    return signature, images, tuple(videos)


SCALE = "scale=w='min(768,iw)':h='min(576,ih)':force_original_aspect_ratio=decrease:force_divisible_by=2"
TIMESTAMPS = re.compile(r'\bn:\s*\d+\s+pts:\s*-?\d+\s+pts_time:([-+.\deE]+)')
CUTS = re.compile(r'lavfi\.scd\.time=([-+.\deE]+)')


def _decode(ffmpeg, path, start, filters, *, width=None):
    cmd = [ffmpeg, '-nostdin', '-xerror', '-hide_banner', '-loglevel', 'info',
           '-filter_threads', '1', '-protocol_whitelist', 'file,pipe',
           '-threads', '1', '-ss', f'{start:.6f}']
    if width is not None:
        cmd += ['-t', f'{width:.6f}']
    cmd += ['-i', str(path), '-map', '0:V:0', '-an', '-sn', '-dn', '-vf', filters]
    if width is None:
        cmd += ['-frames:v', '1']
    cmd += ['-threads', '1', '-fps_mode', 'passthrough', '-c:v', 'mjpeg', '-q:v', '3', '-f', 'image2pipe', 'pipe:1']
    try:
        return subprocess.run(cmd, capture_output=True, timeout=120, check=True)
    except subprocess.SubprocessError as exc:
        raise ValueError('FFmpeg 無法讀取本機影片片段。') from exc


def capture(ffmpeg, path, start, width):
    slot = f'floor(t*{SAMPLE_FPS}+0.0001)'
    previous = f'floor(prev_selected_t*{SAMPLE_FPS}+0.0001)'
    filters = (f'{SCALE},scdet=t={SCENE_THRESHOLD},metadata=mode=print:key=lavfi.scd.time,'
               f"select='isnan(prev_selected_t)+gt({slot},{previous})',showinfo")
    result = _decode(ffmpeg, path, start, filters, width=width)
    log = result.stderr.decode(errors='replace')
    timestamps = list(map(float, TIMESTAMPS.findall(log)))
    cuts = sorted(map(float, CUTS.findall(log)))
    jpegs = [part + b'\xff\xd9' for part in result.stdout.split(b'\xff\xd9') if part]
    if not timestamps or len(jpegs) != len(timestamps):
        raise ValueError('影片抽幀結果與時間戳數量不一致。')
    return timestamps, cuts, jpegs


def read_single_frame(ffmpeg, path, time):
    result = _decode(ffmpeg, path, time, 'scale=160:120')
    return cv2.imdecode(np.frombuffer(result.stdout, dtype=np.uint8), cv2.IMREAD_COLOR)


def _observations(jpegs, timestamps, cuts, video, window, start, model):
    for index, (stamp, jpeg) in enumerate(zip(timestamps, jpegs)):
        frame = cv2.imdecode(np.frombuffer(jpeg, dtype=np.uint8), cv2.IMREAD_COLOR)
        if frame is None:
            raise ValueError('無法解碼本機取樣幀。')
        height, width = frame.shape[:2]
        shot = bisect_right(cuts, stamp + 1e-5)
        digest = sha256(jpeg).hexdigest()
        for row in model.detect(frame):
            x, y, w, h = row[:4]
            box = (max(0, round(x)), max(0, round(y)), min(width, round(x+w)), min(height, round(y+h)))
            edge = min(box[2]-box[0], box[3]-box[1])
            if edge < MIN_FACE_EDGE:
                continue
            try:
                vector = model.encode(frame, row)
                norm = np.linalg.norm(vector)
            except (ValueError, cv2.error, np.linalg.LinAlgError):
                continue
            if isfinite(norm) and norm > 0:
                yield Observation(video, window, index, shot, start + stamp, box,
                                  (vector/norm).astype(np.float32), float(row[14])*min(edge,112), digest)


def scan_video(video, ffmpeg, model):
    faces, frames = [], 0
    for window, (start, width) in enumerate(video.windows):
        timestamps, cuts, jpegs = capture(ffmpeg, video.path, start, width)
        frames += len(timestamps)
        faces.extend(_observations(jpegs, timestamps, cuts, video.id, window, start, model))
    return VideoScan(frames, tuple(faces))


def _cache_key(video):
    return sha256(json.dumps([CACHE_VERSION, video.id, video.key, video.revision,
                              str(video.path), video.size, video.mtime, video.windows]).encode()).hexdigest()


def _pack(scan):
    entries = [(f.video,f.window,f.frame,f.shot,f.time,f.box,f.vector.tolist(),f.quality,f.digest)
               for f in scan.observations]
    return zlib.compress(json.dumps([scan.frames, entries], separators=(',', ':')).encode())


def _unpack(blob):
    count, entries = json.loads(zlib.decompress(blob))
    return VideoScan(count, tuple(Observation(video, window, frame, shot, time, tuple(box),
                                            np.asarray(vector, np.float32), quality, digest)
                                 for video, window, frame, shot, time, box, vector, quality, digest in entries))


def checkpoint_path(database, signature):
    return database.path.parent / 'video-face-work' / f'{signature}.sqlite3'


def collect(videos, checkpoint, model_dir, ffmpeg, workers, progress):
    """Keep completed scans through interruptions; the publisher removes the cache."""
    checkpoint.touch(mode=0o600, exist_ok=True)
    with closing(sqlite3.connect(checkpoint)) as conn:
        conn.execute('CREATE TABLE IF NOT EXISTS scan (revision TEXT PRIMARY KEY, data BLOB NOT NULL)')
        ready, todo = {}, []
        for current in videos:
            key = _cache_key(current)
            saved = conn.execute('SELECT data FROM scan WHERE revision=?', (key,)).fetchone()
            if saved:
                ready[current.id] = _unpack(saved[0])
            else:
                todo.append((current,key))
        progress(len(ready), len(videos))
        if not todo:
            return ready
        cv2.setNumThreads(1)
        model = BuffaloFaceModels(model_dir, threads=max(1, min(4, 6//workers)))

        def run(entry):
            current, key = entry
            try:
                return current, key, scan_video(current, ffmpeg, model)
            except (OSError, ValueError, RuntimeError) as exc:
                raise ValueError(f'Eagle 影片 {current.key}：{exc}') from exc

        with ThreadPoolExecutor(max_workers=workers) as pool:
            for current, key, result in pool.map(run, todo):
                conn.execute('INSERT OR REPLACE INTO scan VALUES(?,?)', (key,_pack(result)))
                conn.commit()
                ready[current.id] = result
                progress(len(ready), len(videos))
    return ready
