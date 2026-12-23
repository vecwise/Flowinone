"""Pinned Eagle inputs, normalized ArcFace vectors and bounded local crops."""
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from pathlib import Path

from sqlalchemy import text

from .album_face_scan import _sample
from .home_scope import browse_scope
from .person_portraits import _crop, _origins, timed_frames
from .user_state import user_state_transaction
from .video_face_candidates import SOURCE_REVISION

MODEL = 'buffalo_l/1'
# A face is usable only while its exact Eagle input is still current.
_CURRENT = f"""
    JOIN catalog_items i ON i.id=s.item_id
    JOIN catalog_origins o ON o.catalog_item_id=i.id AND o.source_kind='eagle'
      AND o.source_key=s.source_key AND o.stale=0
    WHERE s.library=(SELECT source_signature FROM catalog_sync_state WHERE source_kind='eagle')
      AND s.model_version=:model AND i.is_deleted=0
      AND s.source_revision=CAST({SOURCE_REVISION} AS TEXT)"""


LIVE_INPUTS = ' FROM face_scan_inputs s' + _CURRENT
LIVE = ' FROM face_observations f JOIN face_scan_inputs s ON f.item_id=s.item_id' + _CURRENT


def inputs(database, mode, photos, item_id=None):
    from .eagle_library import EagleLibraryService
    if not EagleLibraryService(database).status()['allowed']:
        raise ValueError('請先開啟 Eagle 並切換至已同步的主要資源庫。')
    visible, edges = browse_scope(database, mode, ('eagle',))
    if item_id:
        if item_id not in visible:
            raise LookupError(item_id)
        if visible[item_id]['item_type'] in ('image', 'video'):
            return {item_id}
        members = sorted(i for parent, i in edges if parent == item_id and i in visible
                         and visible[i]['item_type'] == 'image')
        return set(_sample(members, photos))
    albums = defaultdict(list)
    ids = {k for k, v in visible.items() if v['item_type'] in ('image','video')}
    if photos is None:
        return ids
    for album, photo in edges:
        if album in visible and photo in visible and visible[photo]['item_type'] == 'image':
            albums[album].append(photo)
            ids.discard(photo)
    for members in albums.values():
        ids.update(_sample(sorted(members), photos))
    return ids


def observe(model, row, frames, library):
    np, cv = model.np, model.cv
    candidates = []
    for seconds, frame in frames:
        faces = model.detect(frame)
        for face in faces:
            result = _crop(model, frame, face)
            if not result:
                continue
            score, crop = result
            # Keep the landmarks in the same coordinate system as the crop.
            x, y, w, h = map(float, face[:4])
            local = face.copy()
            points = local[4:14].reshape(5, 2)
            points[:] = (points - [x+w/2, y+h/2]) * (224 / (max(w,h)*1.7)) + 112
            candidates.append((score, seconds, len(faces)==1, [x,y,w,h], crop, local))
    result = []
    for score, seconds, single, bbox, crop, local in sorted(candidates, key=lambda c: -c[0]):
        vector = model.encode(crop, local)
        norm = np.linalg.norm(vector)
        if not np.isfinite(norm) or norm <= 0:
            continue
        vector = (vector / norm).astype('<f4')
        ok, jpeg = cv.imencode('.jpg', crop, [cv.IMWRITE_JPEG_QUALITY, 87])
        if not ok:
            continue
        raw = jpeg.tobytes()
        key = [library, MODEL, row.id, row.source_key, row.revision, seconds, bbox]
        ident = sha256(json.dumps(key).encode() + raw).hexdigest()[:32]
        result.append((ident, row.id, vector.tobytes(), score, int(single), seconds, json.dumps(bbox), raw))
        if len(result) >= 6:
            break
    return result


def archive_decisions(conn,item):
    """Keep an audit copy before a different source revision cascades old IDs."""
    from .album_rollout import save
    from src.flowinone.identifiers import new_id
    fields = {}
    for name,query in (
        ('members','SELECT mode,face,cluster,excluded,pinned FROM face_members WHERE face'),
        ('references','SELECT * FROM person_face_references WHERE face_id'),
        ('portraits','SELECT * FROM person_face_covers WHERE face_id'),
        ('covers','SELECT mode,id,cover FROM face_clusters WHERE cover')):
        fields[name] = [dict(row._mapping) for row in conn.exec_driver_sql(
            query+' IN (SELECT id FROM face_observations WHERE item_id=?)',(item,))]
    if any(fields.values()):
        fields['input'] = dict(conn.exec_driver_sql(
            'SELECT * FROM face_scan_inputs WHERE item_id=?',(item,)).one()._mapping)
        save(conn,'retired-face-input:'+new_id(),fields)


def publish(db, signature, root, batch):
    from .video_face_scan import indexed_root
    with user_state_transaction(db) as conn:
        conn.exec_driver_sql('BEGIN IMMEDIATE')
        rows = [r for r, _, _ in batch]
        if indexed_root(db, conn) != (signature, root) or _origins(conn, {r.id for r in rows}) != rows:
            raise ValueError('Eagle 來源已變更，請同步後重新執行。')
        for row, samples, faces in batch:
            # Retain manual references when sampling density changes, but never
            # attach old observations to a new file or a different model.
            if conn.exec_driver_sql("""SELECT 1 FROM face_scan_inputs WHERE item_id=? AND
                (library<>? OR source_key<>? OR source_revision<>? OR model_version<>?)""",
                (row.id, signature, row.source_key, str(row.revision), MODEL)).first():
                archive_decisions(conn,row.id)
                conn.exec_driver_sql('DELETE FROM face_scan_inputs WHERE item_id=?',(row.id,))
            conn.exec_driver_sql("""INSERT INTO face_scan_inputs VALUES(?,?,?,?,?,?)
                ON CONFLICT(item_id) DO UPDATE SET library=excluded.library, source_key=excluded.source_key,
                source_revision=excluded.source_revision,model_version=excluded.model_version,samples=excluded.samples""",
                (row.id, signature, row.source_key, str(row.revision), MODEL, samples))
            conn.exec_driver_sql("""DELETE FROM face_observations WHERE item_id=?
                AND NOT EXISTS(SELECT 1 FROM person_face_covers c WHERE c.face_id=face_observations.id)
                AND NOT EXISTS(SELECT 1 FROM person_face_references r WHERE r.face_id=face_observations.id)
                AND NOT EXISTS(SELECT 1 FROM face_members m WHERE m.face=face_observations.id AND m.pinned)
                AND id NOT IN (SELECT value FROM json_each(?))""", (row.id,json.dumps([f[0] for f in faces])))
            if faces:
                conn.exec_driver_sql('INSERT OR IGNORE INTO face_observations VALUES(?,?,?,?,?,?,?,?)', faces)


def missing_videos(conn, visible):
    """Only revisit live scans with no observations, including no excluded faces."""
    sql = 'SELECT s.item_id' + LIVE_INPUTS + """
        AND i.item_type='video' AND NOT EXISTS(
          SELECT 1 FROM face_observations f WHERE f.item_id=s.item_id)"""
    return visible.intersection(conn.execute(text(sql), {'model': MODEL}).scalars())


def refresh(db, mode, model_dir, workers, ffmpeg, progress, *, photos=4, frames=3, force=False,
            item_id=None, expected_library=None, retry_missing_videos=False):
    from .face_clusters import grouped
    from .album_face_model import BuffaloFaceModels
    from .video_face_scan import indexed_root
    ids = inputs(db, mode, photos, item_id)
    with db.engine.connect() as conn:
        signature, root = indexed_root(db, conn)
        if expected_library and expected_library != signature:
            raise ValueError("Eagle 來源已變更。")
        if retry_missing_videos:
            ids = missing_videos(conn, ids)
        rows = _origins(conn, ids)
        cached = {(i,k,v):n for i,k,v,n in conn.execute(text("""SELECT item_id,source_key,source_revision,samples
            FROM face_scan_inputs WHERE library=:library AND model_version=:model"""),
            dict(library=signature, model=MODEL))}
    work = []
    for row in rows:
        # Some Eagle web shortcuts have a preview and are classified as images.
        if (row.ext or '').lower() == 'url':
            continue
        count = frames if row.item_type == 'video' else 1
        previous = cached.get((row.id, row.source_key, str(row.revision)), 0)
        if force or previous < count or (not row.revision and not retry_missing_videos):
            work.append((row,count))
    if not work:
        grouped(db, mode)
        return dict(checked=0, errors=0)
    model = BuffaloFaceModels(Path(model_dir), threads=1)

    def scan(pair):
        row, count = pair
        try:
            faces = observe(model, row, timed_frames(root, row, ffmpeg, samples=count), signature)
            # Only retry newly scanned videos, never the entire historical library.
            if expected_library and row.item_type == 'video' and not faces and count < 24:
                count = 24
                faces = observe(model, row, timed_frames(root, row, ffmpeg, samples=count), signature)
            return row, count, faces
        except (OSError, RuntimeError, ValueError, model.cv.error):
            return None

    errors = total = 0
    batch_size = 24 if retry_missing_videos or expected_library else 128
    with ThreadPoolExecutor(workers) as pool:
        for start in range(0, len(work), batch_size):
            if expected_library:
                from .face_jobs import enabled
                with db.engine.connect() as conn:
                    if enabled(conn).get(mode) != expected_library:
                        return dict(checked=start, observations=total, errors=errors)
            batch = work[start:start+batch_size]
            results = [result for result in pool.map(scan,batch) if result is not None]
            if expected_library:
                with db.engine.connect() as conn:
                    if enabled(conn).get(mode) != expected_library:
                        return dict(checked=start, observations=total, errors=errors)
            errors += len(batch) - len(results)
            total += sum(len(f) for _,_,f in results)
            if results:
                publish(db, signature, root, results)
            progress(start + len(batch), len(work), errors)
    grouped(db, mode)
    return dict(checked=len(work), observations=total, errors=errors)
