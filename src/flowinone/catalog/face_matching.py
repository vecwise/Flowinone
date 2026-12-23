"""Compare local observations to confirmed faces or consistent solo credits."""
from collections import defaultdict
import base64
import json

from sqlalchemy import text

from src.flowinone.identifiers import utc_now_text
from .browse import CatalogService
from .face_index import LIVE, MODEL
from .person_portraits import _pick_id
from .person_registry import register
from .face_rules import guard, record, separations
from .portrait_references import fallbacks
from .user_state import user_state_transaction

# Use the same cosine distances as the video matcher. Similarity is not a probability.
REVIEW = .50
STRONG = .60


def _parents(edges, visible):
    parents = defaultdict(list)
    for album, photo in edges:
        if (album in visible and photo in visible and visible[album]['item_type'] == 'album'
                and visible[photo]['item_type'] == 'image'):
            parents[photo].append(album)
    return parents


def _automatic(indices, matrix, assignments, separate):
    """A provisional reference must agree with another independent frame."""
    for pos, i in enumerate(indices):
        for j in indices[pos+1:]:
            if frozenset((assignments[i],assignments[j])) in separate:
                continue
            if matrix[i] @ matrix[j] >= STRONG:
                return [i,j]
    return []


def match(conn, rows, owners, visible, edges, decisions, offer):
    if not rows or not conn.exec_driver_sql('SELECT 1 FROM face_observations LIMIT 1').first():
        return
    try:
        import numpy as np
    except ImportError:
        # A portable DB can be opened with just the base dependencies.
        return
    from .face_identity import assignments, rejected_pairs
    mode = next(iter(rows.values()))['mode']
    members = assignments(conn,mode,visible)
    rejected = rejected_pairs(conn,mode,visible,edges,rows)
    parents = _parents(edges, visible)
    blocked = set()
    separate = separations(conn,mode)
    # Legacy pair evidence has no observation ID. It cannot overrule a
    # correction on either work. Live face-specific evidence may still win.
    corrected = set()
    for member in members.values():
        if member.excluded or member.pinned:
            corrected.update(parents.get(member.item_id) or [member.item_id])
    for key, row in rows.items():
        denied = {cluster for target,cluster in rejected if target==key}
        affected = set()
        if denied:
            for member in members.values():
                if member.cluster in denied:
                    affected.update(parents.get(member.item_id) or [member.item_id])
        for work, suggestion in list(row['suggestions'].items()):
            if suggestion['status']=='accepted':
                continue
            seed = suggestion['evidence']['seed']
            if work in corrected or seed in corrected or work in affected or seed in affected:
                del row['suggestions'][work]
    confirmed = set(conn.exec_driver_sql('SELECT target,face_id FROM person_face_references').tuples().all())
    pinned, provisional = defaultdict(list), defaultdict(list)
    faces, vectors = [], []
    sql = 'SELECT f.id,f.item_id,f.seconds,f.single_subject,f.embedding' + LIVE + ' ORDER BY f.quality DESC,f.id'
    for ident, item, seconds, single, blob in conn.execute(text(sql), {'model':MODEL}):
        if item not in visible:
            continue
        member = members.get(ident)
        if member and member.excluded:
            blocked.add(item)
            continue
        if member and member.target in rows:
            evidence = dict(kind='cluster',tier='strong',cluster=member.cluster,peer=ident,photo=item)
            if seconds is not None:
                evidence['times'] = [[None,seconds,None]]
            for work in parents.get(item) or [item]:
                offer(member.target, '', work, evidence)
        index = len(faces)
        faces.append((ident,item,seconds))
        vectors.append(np.frombuffer(blob, dtype='<f4'))
        keys = owners.get(item, ())
        for key in keys:
            if member and ((key,member.cluster) in rejected or
                           (member.target in rows and member.target != key)):
                blocked.add(item)
                continue
            if (key,ident) in confirmed:
                pinned[key].append(index)
            elif (single and len(keys)==1 and len(provisional[key]) < 24
                  and not any(decisions.get((key,i)) == 'accepted' for i in [item,*parents.get(item,())])):
                provisional[key].append(index)
    if not faces:
        return
    matrix = np.stack(vectors)
    assignments_by_index = [members[f].cluster if f in members else None for f,_,_ in faces]
    references = []
    remaining = {}
    for key, row in rows.items():
        refs = pinned[key] or _automatic(provisional[key],matrix,assignments_by_index,separate)
        row['reference_count'] = len(pinned[key])
        row['auto_reference'] = bool(refs and not pinned[key])
        if refs:
            row['reference_source'] = 'pinned' if pinned[key] else 'verified_pair'
            row['indexed_portrait'] = faces[refs[0]][0]
            references.extend((key, *faces[i], matrix[i]) for i in refs)
        else:
            remaining[key] = row
    for key, source, seed, ident, image, blob in fallbacks(conn, remaining, parents, decisions):
        if seed in blocked:
            continue
        vector = np.frombuffer(blob, dtype='<f4')
        if vector.shape != matrix.shape[1:] or not np.isfinite(vector).all():
            continue
        rows[key].update(reference_source=source, cover_reference=ident,
                         reference_image='data:image/jpeg;base64,' + image)
        references.append((key,ident,seed,None,vector))
    # Batch exact dot products to bound memory, even with many manual references.
    for start in range(0,len(references),32):
        group = references[start:start+32]
        scores = np.stack([ref[-1] for ref in group]) @ matrix.T
        for (key, face, seed, current, _), similarities in zip(group,scores):
            for j in np.flatnonzero(similarities >= REVIEW):
                peer, item, timestamp = faces[j]
                member = members.get(peer)
                anchor = members.get(face)
                if member and ((key,member.cluster) in rejected or
                               (member.target in rows and member.target != key)):
                    continue
                if member and anchor and frozenset((member.cluster,anchor.cluster)) in separate:
                    continue
                if member and anchor and member.cluster != anchor.cluster and member.pinned and not member.target:
                    continue
                if item in rows[key]['face_items']:
                    continue
                score = round(min(1., float(similarities[j])), 5)
                evidence = dict(kind='face', tier='strong' if score >= STRONG else 'review',
                                score=score, model=MODEL, reference=face, peer=peer, photo=item,
                                manual=bool(pinned[key]))
                if face.startswith('cover-'):
                    evidence['cover_source'] = rows[key]['reference_source']
                if timestamp is not None:
                    evidence['times'] = [[current, timestamp, round(1-score,5)]]
                for work in parents.get(item) or [item]:
                    offer(key, seed, work, evidence)


def face_images(conn, ids, visible):
    if not ids:
        return {}
    sql = 'SELECT f.id,f.item_id,f.jpeg' + LIVE + ' AND f.id IN (SELECT value FROM json_each(:ids))'
    return {face: 'data:image/jpeg;base64,' + base64.b64encode(jpeg).decode('ascii')
            for face, item, jpeg in conn.execute(text(sql), dict(model=MODEL,ids=json.dumps(sorted(ids))))
            if item in visible}


def reference_options(conn, row, page):
    sql = """SELECT f.id, EXISTS(SELECT 1 FROM person_face_references r
        WHERE r.target=:key AND r.face_id=f.id) pinned""" + LIVE + """
        AND NOT EXISTS (SELECT 1 FROM face_members m WHERE m.mode=:mode AND m.face=f.id AND m.excluded AND NOT EXISTS (SELECT 1 FROM person_face_references a WHERE a.target=:key AND a.face_id=f.id))
        AND f.item_id IN (SELECT value FROM json_each(:items))
        ORDER BY pinned DESC,f.quality DESC,f.id LIMIT 25 OFFSET :offset"""
    values = dict(mode=row['mode'],model=MODEL,key=row['key'],items=json.dumps(sorted(row['face_items'])),offset=24*(page-1))
    choices = conn.execute(text(sql),values).all()
    images = face_images(conn,{r.id for r in choices[:24]},row['face_items'])
    return [dict(id=r.id,image=images[r.id],pinned=r.pinned) for r in choices[:24] if r.id in images], len(choices)>24


def set_reference(db, row, face, remove, cover, revision, *, cluster=None, cover_only=False):
    now = utc_now_text()
    with user_state_transaction(db) as conn:
        conn.exec_driver_sql('BEGIN IMMEDIATE')
        if CatalogService(db).catalog_revision() != revision:
            raise ValueError('作品已變更，請重新整理。')
        sql = 'SELECT f.item_id,s.library,s.source_key,s.source_revision' + LIVE + ' AND f.id=:id'
        selected = conn.execute(text(sql), dict(model=MODEL,id=face)).first()
        if not selected or selected.item_id not in row['face_items']:
            raise ValueError('請重新選擇人物參考臉。')
        action = 'portrait' if cover_only else 'unreference' if remove else 'reference'
        record(conn,row['mode'],action,target=row['key'],
               face=face,cluster=cluster,cover=cover)
        if remove:
            conn.exec_driver_sql('DELETE FROM person_face_references WHERE target=? AND face_id=?',
                                 (row['key'],face))
            return
        if conn.exec_driver_sql('SELECT 1 FROM face_members WHERE mode=? AND face=? AND excluded',
                                (row['mode'],face)).first():
            raise ValueError('請先復原已排除的人臉。')
        guard(conn,row['mode'],cluster,row['key'],face)
        if cluster:
            mode, key = row['mode'], row['key']
            changed = conn.exec_driver_sql("""UPDATE face_clusters SET target=?,cover=?
                WHERE mode=? AND id=? AND target IN ('',?) AND EXISTS
                (SELECT 1 FROM face_members WHERE mode=? AND cluster=? AND face=? AND NOT excluded)""",
                (key,face,mode,cluster,key,mode,cluster,face))
            if changed.rowcount != 1:
                raise ValueError('群組已變更，請重新整理。')
            conn.exec_driver_sql('UPDATE face_members SET pinned=1 WHERE mode=? AND cluster=?',(mode,cluster))
            conn.exec_driver_sql('DELETE FROM face_identity_decisions WHERE mode=? AND cluster=? AND target=?',
                                 (mode,cluster,key))
        if not cover_only:
            person = register(conn,row['mode'],row['key'],row['label'])
            conn.exec_driver_sql('INSERT OR IGNORE INTO person_face_references VALUES(?,?,?,?)',
                                 (row['key'],person,face,now))
        if cover or cover_only:
            data = json.dumps(dict(face_id=face))
            conn.exec_driver_sql("""INSERT OR REPLACE INTO catalog_artifacts
                (id,catalog_item_id,artifact_type,content_json,content_text,provider,version,input_fingerprint,created_at)
                VALUES(?,?,'person_pick',?,?,?,?,?,?)""", (_pick_id(row['key']),selected.item_id,data,
                selected.source_key,selected.library,MODEL,selected.source_revision,now))
            conn.exec_driver_sql('INSERT OR REPLACE INTO person_face_covers VALUES(?,?,?)',
                                 (row['key'],face,_pick_id(row['key'])))
            conn.exec_driver_sql('UPDATE directory_preferences SET cover_id=NULL WHERE target=?',(row['key'],))
