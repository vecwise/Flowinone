"""Reusable feature vectors for the exact JPEGs offered as Eagle person covers."""
import base64
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from pathlib import Path

from sqlalchemy import text

from src.flowinone.identifiers import utc_now_text
from .face_index import MODEL
from .person_portraits import ARTIFACT, _ELIGIBLE, selected_portraits
from .user_state import user_state_transaction

KIND = 'portrait_vector'
VERSION = '1'


def vector_id(item, image):
    return sha256(f'{KIND}:{MODEL}:{VERSION}:{item}:{image}'.encode()).hexdigest()[:32]


def encode(model, image):
    """Retry tightly cropped portraits with a neutral border. Never guess between faces."""
    cv, np = model.cv, model.np
    frame = cv.imdecode(np.frombuffer(base64.b64decode(image, validate=True), np.uint8), cv.IMREAD_COLOR)
    if frame is None:
        return None
    for pad in (0, 16, 32, 48, 64):
        sample = (cv.copyMakeBorder(frame, pad, pad, pad, pad, cv.BORDER_CONSTANT, value=(128,128,128))
                  if pad else frame)
        faces = model.detect(sample)
        if len(faces) > 1:
            return None
        if len(faces) == 1:
            vector = model.encode(sample, faces[0])
            norm = np.linalg.norm(vector)
            if np.isfinite(norm) and norm > 0:
                return base64.b64encode((vector / norm).astype('<f4').tobytes()).decode('ascii')
    return None


def _sources(conn, items):
    sql = """SELECT a.catalog_item_id,a.artifact_type,a.content_json,a.content_text,
                  a.provider,a.input_fingerprint""" + _ELIGIBLE + """
        AND a.artifact_type IN (:kind,'person_pick')
        AND NOT EXISTS (SELECT 1 FROM person_face_covers c WHERE c.artifact_id=a.id)
        AND json_type(a.content_json)<>'object'
        AND i.id IN (SELECT value FROM json_each(:ids))"""
    for item, kind, data, origin, library, revision in conn.execute(
            text(sql), {'kind': ARTIFACT, 'ids': json.dumps(sorted(items))}):
        images = [f['image'] for f in json.loads(data)] if kind == ARTIFACT else [json.loads(data)]
        for image in images:
            yield vector_id(item,image), (item, image, origin, library, revision)


def available(conn, ids):
    if not ids:
        return set()
    sql = 'SELECT a.id' + _ELIGIBLE + """
        AND a.artifact_type=:kind AND a.model=:model AND a.version=:version
        AND a.id IN (SELECT value FROM json_each(:ids))"""
    params = dict(kind=KIND, model=MODEL, version=VERSION, ids=json.dumps(sorted(ids)))
    return set(conn.execute(text(sql), params).scalars())


def refresh(db, mode, model_dir, workers=3):
    from .album_face_model import BuffaloFaceModels
    from .browse import CatalogService
    from .directories import directory

    catalog = CatalogService(db)
    if not catalog._eagle_allowed():
        raise ValueError('請開啟已同步的 Eagle 主要資源庫。')
    revision = catalog.catalog_revision()
    people = directory(db,'people',mode,('eagle',),refresh=True)
    items = {item for row in people.values() for item in row['face_items']}
    with db.engine.connect() as conn:
        sources = dict(_sources(conn,items))
        for ident in available(conn, sources):
            sources.pop(ident)
    if not sources:
        return dict(checked=0, encoded=0)
    model = BuffaloFaceModels(Path(model_dir),threads=1)

    def process(pair):
        ident, (item, image, origin, library, fingerprint) = pair
        try:
            encoded = encode(model,image)
        except (ValueError, model.cv.error):
            return None
        if encoded:
            return (ident,item,KIND,json.dumps(encoded),origin,library,MODEL,VERSION,fingerprint,utc_now_text())

    with ThreadPoolExecutor(workers) as pool:
        records = [record for record in pool.map(process,sources.items()) if record]
    if records:
        with user_state_transaction(db) as conn:
            conn.exec_driver_sql('BEGIN IMMEDIATE')
            if catalog.catalog_revision() != revision:
                raise ValueError('掃描期間作品已變更，請重新執行。')
            conn.exec_driver_sql("""INSERT OR REPLACE INTO catalog_artifacts
                (id,catalog_item_id,artifact_type,content_json,content_text,provider,model,version,input_fingerprint,created_at)
                VALUES(?,?,?,?,?,?,?,?,?,?)""",records)
    return dict(checked=len(sources),encoded=len(records))


def fallbacks(conn, rows, parents, decisions):
    """Use a current cover only as a query, never as matching evidence for other people."""
    manual = dict(conn.exec_driver_sql('SELECT target,cover_id FROM directory_preferences WHERE cover_id IS NOT NULL').tuples().all())
    cards = [row for row in rows.values() if manual.get(row['key']) not in row['members']]
    candidates = {}
    for key, (item, image, source) in selected_portraits(conn,cards).items():
        if source in ('display-only','indexed_cover'):
            continue
        if source == 'auto_cover' and any(decisions.get((key,i)) == 'accepted'
                                          for i in [item,*parents.get(item,())]):
            continue
        ident = vector_id(item,image)
        candidates.setdefault(ident,[]).append((key,item,image,source))
    if not candidates:
        return
    sql = 'SELECT a.id,a.content_json' + _ELIGIBLE + """
        AND a.artifact_type=:kind AND a.model=:model AND a.version=:version
        AND a.id IN (SELECT value FROM json_each(:ids))"""
    params = dict(kind=KIND,model=MODEL,version=VERSION,ids=json.dumps(list(candidates)))
    for ident, data in conn.execute(text(sql),params):
        vector = base64.b64decode(json.loads(data))
        for key,item,image,source in candidates[ident]:
            yield key, source, item, 'cover-'+ident, image, vector
