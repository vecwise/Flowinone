"""Incremental Eagle clusters. Existing assignments never drift on a later scan."""
from collections import defaultdict
import json

from sqlalchemy import text

from src.flowinone.identifiers import new_id
from .face_index import _CURRENT, MODEL
from .face_matching import STRONG, _parents
from .home_scope import browse_scope


def observations(conn, mode, visible, clusters=None):
    sql = """SELECT f.id, f.item_id, f.seconds, f.single_subject, m.cluster, m.excluded, c.label, c.target, c.cover
        FROM face_observations f
        LEFT JOIN face_members m ON m.face=f.id AND m.mode=:mode
        LEFT JOIN face_clusters c ON c.mode=m.mode AND c.id=m.cluster
        JOIN face_scan_inputs s ON f.item_id=s.item_id"""
    sql += _CURRENT
    params = dict(mode=mode, model=MODEL)
    if clusters is not None:
        sql += ' AND m.cluster IN (SELECT value FROM json_each(:clusters))'
        params['clusters'] = json.dumps(sorted(clusters))
    return [r for r in conn.execute(text(sql + ' ORDER BY f.quality DESC,f.id'), params)
            if r.item_id in visible]


def _assign(db, rows, mode, blocked=()):
    import numpy as np

    # Keep one high-quality anchor per existing group. Score new faces against
    # old anchors in blocks, then against anchors created within their block.
    anchors = {}
    pending = []
    for row in rows:
        if not row.cluster:
            pending.append(row.id)
        elif not row.excluded and row.cluster not in blocked:
            anchors.setdefault(row.cluster, row.id)
    if not pending:
        return
    ids = [*anchors.values(), *pending]
    with db.engine.connect() as conn:
        blobs = dict(conn.exec_driver_sql("""SELECT id,embedding FROM face_observations
            WHERE id IN (SELECT value FROM json_each(?))""", (json.dumps(ids),)).all())
    if len(blobs) != len(ids):
        return None
    vectors = np.stack([np.frombuffer(blobs[i], '<f4') for i in ids])
    del blobs
    keys = list(anchors)
    indices = list(range(len(keys)))
    created, members = [], []
    for start in range(0, len(pending), 256):
        offset = len(anchors) + start
        batch = vectors[offset:offset+256]
        best = np.full(len(batch), -1., dtype=np.float32)
        nearest = np.zeros(len(batch), dtype=int)
        for first in range(0, len(indices), 4096):
            scores = batch @ vectors[indices[first:first+4096]].T
            local = scores.argmax(axis=1)
            values = scores[np.arange(len(batch)), local]
            replace = values > best
            nearest[replace] = first + local[replace]
            best[replace] = values[replace]
        internal = batch @ batch.T
        for n in range(len(batch)):
            if best[n] < STRONG:
                nearest[n] = len(keys)
                keys.append(new_id())
                indices.append(offset+n)
                created.append((mode, keys[-1]))
                better = internal[:, n] > best
                best[better] = internal[better, n]
                nearest[better] = len(keys)-1
            members.append((mode, pending[start+n], keys[nearest[n]]))
    return created, members


def grouped(db, mode, visible=None):
    from .face_jobs import enabled
    with db.engine.connect() as conn:
        auto = bool(enabled(conn).get(mode))
    if visible is None or auto:
        visible, edges = browse_scope(db, mode, ('eagle',))
    # While scanning, only the album worker may claim new single-subject pages.
    reserved = {p for a,p in edges if a in visible and visible[a]['item_type']=='album'
                and p in visible and visible[p]['item_type']=='image'} if auto else set()
    # A long first pass must not block catalog writes. Face IDs are immutable.
    # Recheck the projection before publishing so concurrent edits always win.
    for _ in range(3):
        with db.engine.connect() as conn:
            rows = observations(conn, mode, visible)
        if not any(not r.cluster for r in rows):
            return rows
        from .album_policy import locks
        with db.engine.connect() as conn:
            blocked = locks(conn,mode)
        assignable = [r for r in rows if r.cluster or not (r.single_subject and r.item_id in reserved)]
        if not any(not r.cluster for r in assignable):
            return [r for r in rows if r.cluster]
        plan = _assign(db, assignable, mode, blocked)
        if not plan:
            continue
        created, members = plan
        with db.write_transaction() as conn:
            conn.exec_driver_sql('BEGIN IMMEDIATE')
            if locks(conn,mode)!=blocked or observations(conn, mode, visible) != rows:
                continue
            if created:
                conn.exec_driver_sql('INSERT INTO face_clusters(mode,id) VALUES(?,?)', created)
            conn.exec_driver_sql('INSERT INTO face_members(mode,face,cluster) VALUES(?,?,?)', members)
            from .browse import CatalogService
            CatalogService.mark_browse_data_changed(db,connection=conn)
            return [r for r in observations(conn, mode, visible) if r.cluster]
    # An active scan may publish batches faster than the initial match pass.
    # Its final refresh will pick up the remaining faces.
    with db.engine.connect() as conn:
        return [r for r in observations(conn, mode, visible) if r.cluster]


def groups(rows, visible, edges, people):
    parents = _parents(edges, visible)
    result = {}
    for row in rows:
        if row.cluster not in result:
            result[row.cluster] = dict(id=row.cluster, label=row.label, target=row.target,
                                       cover=None, faces=[], excluded=[], works=defaultdict(list), recent='')
        group = result[row.cluster]
        if row.excluded:
            group['excluded'].append(row)
            continue
        group['faces'].append(row)
        if not group['cover'] or row.cover == row.id:
            group['cover'] = row.id
        for item in parents[row.item_id] or [row.item_id]:
            group['works'][item].append(row)
            group['recent'] = max(group['recent'], visible[item]['added_at'] or '')
    for group in result.values():
        target = group['target']
        group['person'] = people.get(target)
        group['confirmed'] = bool(group['person'] or group['label'])
        group['name'] = group['label'] or group['person'] or '未命名人物 ' + group['id'][:6].upper()
        group['count'] = len(group['works'])
        group['counts'] = {kind: sum(visible[i]['item_type'] == kind for i in group['works'])
                           for kind in ('video','image','album')}
    return result


def edit(conn, mode, group, action, selected, label, target, destination):
    from .face_rules import guard, inherit, record, Dispute
    key = group['id']
    record(conn,mode,action,cluster=key,previous=group['target'],target=target,
           faces=sorted(selected),other=destination['id'] if destination else None,
           previous_label=group['label'],label=label,previous_cover=group['cover'])
    members = group['excluded'] if action == 'restore' else group['faces']
    if action == 'identity':
        guard(conn,mode,key,target)
        conn.exec_driver_sql('UPDATE face_clusters SET label=?,target=? WHERE mode=? AND id=?',
                             (label, target, mode, key))
        conn.exec_driver_sql('UPDATE face_members SET pinned=1 WHERE mode=? AND cluster=?', (mode,key))
        return key
    if action == 'merge':
        if not destination or destination['id'] == key or not destination['faces']:
            raise ValueError('請選擇另一個群組。')
        other = destination['id']
        if destination['target'] and not group['target']:
            raise ValueError('請從已關聯人物的群組發起合併。')
        target = group['target']
        if target:
            guard(conn,mode,other,target)
        refs = {r[0] for r in conn.exec_driver_sql('''SELECT DISTINCT r.target FROM person_face_references r
             JOIN face_members m ON m.face=r.face_id WHERE m.mode=? AND m.cluster IN (?,?)
             AND r.target LIKE ?''',(mode,key,other,f'dir-people-{mode}-%'))}
        if len(refs)>1:
            raise Dispute(mode,key,sorted(refs)[0],'','兩群已有不同參考臉')
        inherit(conn,mode,other,key,False)
        # Keep the current group and its display settings.
        conn.exec_driver_sql('UPDATE face_members SET cluster=?, pinned=1 WHERE mode=? AND cluster IN (?,?)',
                             (key, mode, key, destination['id']))
        conn.exec_driver_sql('DELETE FROM face_clusters WHERE mode=? AND id=?', (mode,destination['id']))
        return key
    if not selected or not selected <= {r.id for r in members}:
        raise ValueError('請選擇目前群組中的人臉。')
    if action=='exclude':
        ref = conn.exec_driver_sql("""SELECT face_id,target FROM person_face_references
            WHERE face_id IN (SELECT value FROM json_each(?)) AND target LIKE ?""",
            (json.dumps(sorted(selected)),f'dir-people-{mode}-%')).first()
        if ref:
            raise Dispute(mode,key,ref.target,ref.face_id,'要排除的臉已是人工參考臉')
    if action == 'cover' and len(selected) == 1:
        conn.exec_driver_sql('UPDATE face_clusters SET cover=? WHERE mode=? AND id=?',
                             (next(iter(selected)),mode,key))
    elif action == 'split' and len(selected) < len(members):
        key = new_id()
        conn.exec_driver_sql('INSERT INTO face_clusters(mode,id) VALUES(?,?)', (mode,key))
    elif action not in ('exclude','restore'):
        raise ValueError('封面限一張。拆分時請至少留一張在原群組。')
    if action=='split':
        inherit(conn,mode,group['id'],key,True)
        record(conn,mode,'separate',cluster=group['id'],other=key)
    ids = json.dumps(sorted(selected))
    if action in ('split','exclude'):
        conn.exec_driver_sql("""UPDATE face_clusters SET cover=NULL WHERE mode=? AND id=?
            AND cover IN (SELECT value FROM json_each(?))""", (mode,group['id'],ids))
    conn.exec_driver_sql("""UPDATE face_members SET pinned=1,cluster=?,excluded=?
        WHERE mode=? AND cluster=? AND face IN (SELECT value FROM json_each(?))""",
        (key, int(action=='exclude'),mode,group['id'],ids))
    return key
