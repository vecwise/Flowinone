"""Offline Eagle portrait candidates, independent of similarity groups."""
import base64
from collections import Counter, defaultdict
from hashlib import sha256
import json
from math import isfinite
from pathlib import Path

from sqlalchemy import text

from src.flowinone.identifiers import utc_now_text
from .album_face_scan import _sample
from .video_face_candidates import SOURCE_REVISION

VERSION = '1'
ARTIFACT = 'person_portraits'


def _origins(conn, ids):
    return conn.execute(text(f"""SELECT i.id, i.item_type, i.duration_seconds, o.source_key,
        json_extract(o.metadata_json,'$.ext') ext, {SOURCE_REVISION} revision
        FROM json_each(:ids) wanted CROSS JOIN catalog_items i ON i.id=wanted.value
        JOIN catalog_origins o ON o.catalog_item_id=i.id
        WHERE o.source_kind='eagle' AND o.stale=0 AND i.is_deleted=0
        AND i.item_type IN ('image','video') ORDER BY i.id,o.source_key"""),
        {'ids': json.dumps(sorted(ids))}).all()


def _inputs(database, mode, retry_missing):
    from .directories import directory
    from .home_scope import browse_scope
    from .video_face_scan import indexed_root

    visible, edges = browse_scope(database, mode, ('eagle',))
    rows = directory(database, 'people', mode, ('eagle',))
    if retry_missing:
        owners = Counter(i for row in rows.values() for i in row['face_items'])
        videos = {i for row in rows.values() if 'auto_face' not in row
                  for i in row['face_items'] if owners[i] == 1 and visible[i]['item_type'] == 'video'}
        with database.engine.connect() as conn:
            signature, root = indexed_root(database, conn)
            return signature, root, _origins(conn, videos)
    works = {item for row in rows.values() for item in row['members']}
    albums = defaultdict(list)
    for album, photo in edges:
        if album in works and photo in visible:
            albums[album].append(photo)
    for photos in albums.values():
        works.update(_sample(sorted(photos), 12))
    with database.engine.connect() as conn:
        signature, root = indexed_root(database, conn)
        return signature, root, _origins(conn, works)


def timed_frames(root, row, ffmpeg, retry_missing=False, samples=None):
    from .album_face_scan import _original
    from .video_face_scan import _original as video_original, _decode, SCALE, EAGLE_KEY
    from src.file_handler.item_db import _get_video_duration_seconds
    import cv2
    import numpy as np

    if not EAGLE_KEY.fullmatch(row.source_key):
        raise ValueError('無效的 Eagle 作品識別。')
    if row.item_type == 'image':
        path = _original(root, row.source_key, row.ext)
        raw = path.read_bytes()
        if not raw:
            raise ValueError('圖片內容為空。')
        frame = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_COLOR)
        if frame is None and raw.startswith(b'\xff\xd8') and not raw.endswith(b'\xff\xd9'):
            # Recover JPEG scanlines in memory without changing global Pillow settings.
            frame = cv2.imdecode(np.frombuffer(raw + b'\xff\xd9', np.uint8), cv2.IMREAD_COLOR)
        if frame is None:
            # Some OpenCV builds have no GIF decoder. Read only the first frame.
            from PIL import Image, ImageOps
            try:
                with Image.open(path) as image:
                    rgb = ImageOps.exif_transpose(image).convert('RGB')
                    frame = cv2.cvtColor(np.asarray(rgb), cv2.COLOR_RGB2BGR)
            except Image.DecompressionBombError as exc:
                raise ValueError('圖片過大。') from exc
        yield None, frame
        return
    path = video_original(root, row.source_key, row.ext)
    duration = row.duration_seconds or _get_video_duration_seconds(str(path))
    if not duration or not isfinite(duration) or duration <= 0:
        raise ValueError('無法取得影片長度。')
    decoded = []
    ratios = [.1, .25, .4, .55, .7, .85, .04, .18, .33, .48, .63, .78, .92]
    if retry_missing:
        ratios.extend((n + .5) / 96 for n in range(96))
    if samples:
        ratios = [(n + .5) / samples for n in range(samples)]

    def read(ratio):
        try:
            data = _decode(ffmpeg, path, duration * ratio, SCALE).stdout
        except ValueError:
            return None
        if data:
            return cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)

    for ratio in ratios:
        frame = read(ratio)
        if frame is not None:
            decoded.append(ratio)
            yield duration * ratio, frame
    if not decoded:
        raise ValueError('無法解碼影片。')
    if samples and samples >= 24 and len(decoded) < samples:
        # Audio or container padding can extend beyond the last video frame.
        # Try interleaved positions between successful seeks, preferring the
        # widest gaps. Do not repeat a failed seek or retry indefinitely.
        gaps = sorted(zip(decoded, decoded[1:]), key=lambda p: round(p[1]-p[0], 10), reverse=True)
        missing = samples - len(decoded)
        tried = {round(r, 10) for r in ratios}
        for left, right in gaps:
            ratio = (left + right) / 2
            if round(ratio, 10) in tried:
                continue
            frame = read(ratio)
            if frame is not None:
                yield duration * ratio, frame
                missing -= 1
                if not missing:
                    break


def _frames(root, row, ffmpeg, retry_missing):
    for _, frame in timed_frames(root, row, ffmpeg, retry_missing):
        yield frame


def _crop(model, frame, face):
    """Center the face, padding at the boundary instead of clipping the eyes."""
    cv = model.cv
    x, y, w, h = map(float, face[:4])
    height, width = frame.shape[:2]
    edge = min(w, h)
    if edge < 32 or max(w, h) > max(height, width):
        return
    center = (x + w / 2, y + h / 2)
    if not (0 < center[0] < width and 0 < center[1] < height):
        return
    side = max(w, h) * 1.7
    scale = 224 / side
    matrix = model.np.array([[scale, 0, 112 - center[0]*scale],
                             [0, scale, 112 - center[1]*scale]])
    crop = cv.warpAffine(frame, matrix, (224, 224), borderMode=cv.BORDER_REPLICATE)
    gray = cv.cvtColor(crop[56:168, 56:168], cv.COLOR_BGR2GRAY)
    sharpness = min(1., cv.Laplacian(gray, cv.CV_64F).var() / 200)
    eyes = face[4:8].reshape(2, 2)
    tilt = abs(float(eyes[0, 1] - eyes[1, 1])) / edge
    quality = float(face[14]) * (min(edge/160, 1.) + sharpness + 1.) / (1. + tilt)
    return quality, crop


def _scan(model, frames):
    candidates = []
    for frame in frames:
        faces = model.detect(frame)
        for face in faces:
            result = _crop(model, frame, face)
            if result:
                score, crop = result
                candidates.append((len(faces) == 1, score, crop))
    # Only one clear subject can be picked automatically. Shared frames remain
    # available to a human even when the automatic choice is ambiguous.
    selected = []
    for single, score, crop in sorted(candidates, key=lambda v: v[:2], reverse=True):
        if len(model.detect(crop)) != 1:
            continue
        ok, jpeg = model.cv.imencode('.jpg', crop, [model.cv.IMWRITE_JPEG_QUALITY, 88])
        if ok:
            selected.append({'single':single, 'score':round(score, 5),
                             'image':base64.b64encode(jpeg).decode('ascii')})
        if len(selected) == 3:
            break
    return selected


def refresh(database, mode, model_dir, workers, ffmpeg, progress, *, force=False, retry_missing=False):
    from concurrent.futures import ThreadPoolExecutor
    from .album_face_model import BuffaloFaceModels
    from .user_state import user_state_transaction
    from .video_face_scan import indexed_root

    signature, root, rows = _inputs(database, mode, retry_missing)
    if not force and not retry_missing:
        # The shared index already exposes these crops in the reference picker.
        # Leave explicit rescans available for denser legacy frame sampling.
        from .face_index import LIVE, MODEL
        with database.engine.connect() as conn:
            indexed = set(conn.execute(text('SELECT DISTINCT f.item_id' + LIVE +
                ' AND f.item_id IN (SELECT value FROM json_each(:ids))'),
                dict(model=MODEL,ids=json.dumps([r.id for r in rows]))).scalars())
            cached = set(conn.execute(text("""SELECT catalog_item_id,content_text,input_fingerprint FROM catalog_artifacts
                WHERE artifact_type=:kind AND version=:version AND provider=:library AND is_current=1"""),
                dict(kind=ARTIFACT, version=VERSION, library=signature)).all())
        rows = [r for r in rows if r.id not in indexed and
                (not r.revision or (r.id, r.source_key, str(r.revision)) not in cached)]
    if not rows:
        return {'checked':0}
    model = BuffaloFaceModels(Path(model_dir), threads=1)

    def process(row):
        try:
            return _scan(model, _frames(root, row, ffmpeg, retry_missing))
        except (OSError, ValueError, RuntimeError, model.cv.error):
            return None

    results = []
    errors = 0
    with ThreadPoolExecutor(workers) as pool:
        for n, (row, faces) in enumerate(zip(rows, pool.map(process, rows)), 1):
            if faces is None:
                errors += 1
            else:
                results.append(dict(id=sha256(f'{ARTIFACT}:{row.id}'.encode()).hexdigest()[:32],
                    item=row.id, kind=ARTIFACT, data=json.dumps(faces), origin=row.source_key,
                    library=signature, version=VERSION, revision=str(row.revision), now=utc_now_text()))
            if n % 20 == 0 or n == len(rows):
                progress(n, len(rows), errors)
    if not results:
        raise ValueError('沒有可讀取的作品，保留原有縮圖。')
    with user_state_transaction(database) as conn:
        conn.exec_driver_sql('BEGIN IMMEDIATE')
        if indexed_root(database, conn) != (signature, root) or _origins(conn, {r.id for r in rows}) != rows:
            raise ValueError('掃描期間 Eagle 索引已變動，請重新執行。')
        conn.execute(text("""INSERT OR REPLACE INTO catalog_artifacts
            (id,catalog_item_id,artifact_type,content_json,content_text,provider,version,input_fingerprint,created_at)
            VALUES(:id,:item,:kind,:data,:origin,:library,:version,:revision,:now)"""), results)
    return {'checked':len(rows), 'with_faces':sum(r['data'] != '[]' for r in results), 'errors':errors}


# Require the same indexed origin, source version and library that produced the crop.
_ELIGIBLE = f""" FROM catalog_artifacts a
    JOIN catalog_items i ON i.id=a.catalog_item_id
    JOIN catalog_origins o ON o.catalog_item_id=i.id AND o.source_kind='eagle'
        AND o.source_key=a.content_text AND o.stale=0
    WHERE a.is_current=1 AND i.is_deleted=0 AND a.input_fingerprint=CAST({SOURCE_REVISION} AS TEXT)
        AND a.provider=(SELECT source_signature FROM catalog_sync_state WHERE source_kind='eagle')"""


def assign_candidates(conn, rows, visible, edges):
    owners = defaultdict(set)
    for key, row in rows.items():
        for item in row['members']:
            owners[item].add(key)
    # An image-only credit is more specific than a whole-album credit.
    inherited = defaultdict(set)
    for album, photo in edges:
        if photo in visible and photo not in owners and album in owners:
            inherited[photo].update(owners[album])
    owners.update(inherited)
    for item, keys in owners.items():
        for key in keys:
            rows[key].setdefault('face_items', set()).add(item)
    sql = """SELECT a.catalog_item_id,json_extract(a.content_json,'$[0].score') score""" + _ELIGIBLE + """
        AND a.artifact_type=:kind AND json_extract(a.content_json,'$[0].single')=1
        ORDER BY score DESC,a.catalog_item_id"""
    for item, _ in conn.execute(text(sql), {'kind': ARTIFACT}):
        keys = owners.get(item)
        if keys and len(keys) == 1:
            rows[next(iter(keys))].setdefault('auto_face', item)
    return owners


def _pick_id(key):
    return sha256(f'person_pick:{key}'.encode()).hexdigest()[:32]


def choices(conn, row):
    """Show ambiguous faces only as explicit choices for this person's visible works."""
    from .portrait_references import available, vector_id
    items = row.get('face_items')
    if not items:
        return []
    sql = 'SELECT a.catalog_item_id,a.content_json' + _ELIGIBLE + """
        AND a.artifact_type=:kind AND i.id IN (SELECT value FROM json_each(:ids))"""
    options = []
    for item, data in conn.execute(text(sql), {'kind': ARTIFACT, 'ids': json.dumps(sorted(items))}):
        for face in json.loads(data):
            image = face['image']
            token = sha256((item + image).encode()).hexdigest()
            options.append(dict(token=token, item=item, image=image, score=face['score'],
                                vector=vector_id(item,image)))
    indexed = available(conn, {face['vector'] for face in options})
    for face in options:
        face['can_match'] = face.pop('vector') in indexed
    return sorted(options, key=lambda f: (-f['score'], f['token']))


def choose(conn, row, token, *, use_for_matching=True):
    """Pin a copy so future scans cannot silently change a manual choice."""
    face = next((f for f in choices(conn, row) if f['token'] == token), None)
    if not face:
        raise LookupError('候選封面已變動，請重新選擇。')
    conn.execute(text("""INSERT OR REPLACE INTO catalog_artifacts
        (id,catalog_item_id,artifact_type,content_json,content_text,provider,version,input_fingerprint,created_at,model)
        SELECT :id,catalog_item_id,'person_pick',:data,content_text,provider,version,input_fingerprint,:now,:policy
        FROM catalog_artifacts WHERE catalog_item_id=:item AND artifact_type=:kind AND is_current=1"""),
        dict(id=_pick_id(row['key']), item=face['item'], data=json.dumps(face['image']),
             kind=ARTIFACT, now=utc_now_text(), policy=None if use_for_matching else 'display-only'))
    conn.execute(text("UPDATE directory_preferences SET cover_id=NULL WHERE target=:key"), {'key':row['key']})


def forget_choice(conn, key):
    conn.execute(text("DELETE FROM catalog_artifacts WHERE id=:id AND artifact_type='person_pick'"),
                 {'id':_pick_id(key)})


def selected_portraits(conn, cards):
    people = {_pick_id(row['key']): row for row in cards if row.get('face_items')}
    if not people:
        return {}
    ids = [row['auto_face'] for row in people.values() if 'auto_face' in row]
    sql = 'SELECT a.id,a.catalog_item_id,a.content_json,a.model' + _ELIGIBLE + """
        AND ((a.artifact_type=:kind AND i.id IN (SELECT value FROM json_each(:ids)))
          OR (a.artifact_type='person_pick' AND a.id IN (SELECT value FROM json_each(:keys))))"""
    automatic, chosen = {}, {}
    from .face_index import LIVE, MODEL
    linked = dict(conn.execute(text("""SELECT c.artifact_id,f.jpeg FROM person_face_covers c
        JOIN face_observations f ON f.id=c.face_id WHERE c.artifact_id IN (SELECT value FROM json_each(:keys))
        AND f.id IN (SELECT f.id""" + LIVE + " AND f.id=c.face_id)"),
        dict(model=MODEL,keys=json.dumps(list(people)))).all())
    for key, item, data, policy in conn.execute(text(sql), dict(kind=ARTIFACT, ids=json.dumps(ids), keys=json.dumps(list(people)))):
        if key in people:
            if item in people[key]['face_items']:
                if key in linked:
                    chosen[key] = (item,base64.b64encode(linked[key]).decode('ascii'),'indexed_cover')
                elif isinstance(image := json.loads(data),str):
                    chosen[key] = (item,image,'display-only' if policy == 'display-only' else 'manual_cover')
        elif faces := json.loads(data):
            automatic[item] = (item, faces[0]['image'], 'auto_cover')
    selected = {}
    for key, row in people.items():
        choice = chosen.get(key) or automatic.get(row.get('auto_face'))
        if choice:
            selected[row['key']] = choice
    return selected


def apply_portraits(conn, cards):
    from .face_matching import face_images
    selected = selected_portraits(conn,cards)
    fallback = [r for r in cards if r.get('indexed_portrait') and r['key'] not in selected]
    images = face_images(conn,[r['indexed_portrait'] for r in fallback],
                         {item for r in fallback for item in r['face_items']})
    for row in fallback:
        if row['indexed_portrait'] in images:
            row['cover'] = images[row['indexed_portrait']]
            row['frame'] = (50,50,1)
    for row in cards:
        if row['key'] in selected:
            _, image, _ = selected[row['key']]
            row['cover'] = 'data:image/jpeg;base64,' + image
            row['frame'] = (50, 50, 1)
