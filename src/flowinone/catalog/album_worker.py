"""Publish only previously unassigned Eagle page faces after a complete scan."""
import json

from src.flowinone.identifiers import new_id
from . import album_cache, album_incremental, album_linkage, album_policy, album_rollout
from .browse import CatalogService
from .face_jobs import enabled
from .face_tuning import read_sample
from .home_scope import browse_scope


def vectors(conn,d,ids):
    import numpy as np
    rows = conn.exec_driver_sql("""SELECT id,embedding FROM face_observations
        WHERE id IN (SELECT value FROM json_each(?))""",(json.dumps(sorted(ids)),))
    for f,blob in rows:
        v = np.frombuffer(blob,'<f4')
        if not np.isfinite(v).all() or abs(float(v@v)-1)>.01:
            raise ValueError('人臉向量未正規化')
        d.vectors[f] = v
    if ids-d.vectors.keys():
        raise RuntimeError('人臉資料已變更，請重試')


def update(db,mode,library):
    revision = CatalogService(db).catalog_revision()
    visible,edges = browse_scope(db,mode,('eagle',))
    component = 'album-cache:'+mode+':'+library
    with db.engine.connect() as conn:
        if enabled(conn).get(mode)!=library:
            return {}
        state = album_rollout.read(conn,component)
        blocked,confirmed = album_policy.constraints(conn,mode)
        d = read_sample(conn,mode,visible,edges,vectors=False,pending=True)
        prefix = 'dir-people-'+mode+'-'
        rejected = {(a,t[len(prefix):]) for a,t in conn.exec_driver_sql(
            "SELECT item_id,target FROM person_work_suggestions WHERE status='rejected'")
            if t.startswith(prefix)}
        pending = {f for f,key in d.old.items() if key is None}
        previous = state.get('albums',{})
        local = album_cache.eligible(d,set())
        # Revisit a formerly hidden page even when its content hash is unchanged.
        if pending:
            previous = {a:entry for a,entry in previous.items()
                        if not any(d.faces[p] in pending for p in local.albums.get(a,()))}
        groups,cache,changed = album_cache.summaries(local,previous,lambda ids:vectors(conn,d,ids))
        if not changed and not pending:
            return dict(changed=0,assigned=0)
    links = album_linkage.evidence(d,groups,8,changed=changed)
    members,review = album_incremental.assign(d,groups,links,blocked=blocked,confirmed=confirmed,rejected=rejected)
    album_incremental.duplicates(local,changed,members,blocked,confirmed)
    if members.keys()-pending or set(members.values()) & blocked:
        raise RuntimeError('既有分群受到保護')
    # Never fall back to single-anchor matching for an ambiguous album.
    for f in pending-members.keys():
        members[f] = new_id()
    active = {a for a in changed if a in d.albums}
    pairs = [pair for pair in state.get('pairs',[]) if all(a not in changed for a,_ in pair)]
    uncertain = [pair for pair in state.get('uncertain',[]) if all(a not in changed for a,_ in pair)]
    for (a,b),(center,two,_) in sorted(links.items()):
        pair = [(k,groups[k].representatives[0]) for k in (a,b)]
        if center>=.60 and two>=.50 and d.credits.get(a) and d.credits.get(b) and d.credits[a]!=d.credits[b]:
            pairs.append(pair)
        elif (a in review or b in review) and center>=.55 and two>=.45:
            uncertain.append(pair)
    for a in changed & groups.keys():
        cache[a]['decision'] = ('review' if a in review else 'incremental'
                                if pending.intersection(groups[a].faces) else 'existing')
    stats = dict(changed=len(active),removed=len(changed-active),assigned=len(members),
                 review=len(review),reused=len(cache)-len(active))
    with db.write_transaction() as conn:
        conn.exec_driver_sql('BEGIN IMMEDIATE')
        if enabled(conn).get(mode)!=library:
            return {}
        if (CatalogService(db).catalog_revision()!=revision or
                album_policy.constraints(conn,mode)!=(blocked,confirmed)):
            raise RuntimeError('分群或人工資料已更新，請重試')
        if members:
            created = set(members.values())-set(d.old.values())
            if created:
                conn.exec_driver_sql('INSERT INTO face_clusters(mode,id) VALUES(?,?)',
                                     [(mode,k) for k in created])
            conn.exec_driver_sql('INSERT INTO face_members(mode,face,cluster) VALUES(?,?,?)',
                                 [(mode,f,k) for f,k in members.items()])
        album_rollout.save(conn,component,dict(version=album_cache.VERSION,albums=cache,
            stats=stats,pairs=pairs,uncertain=uncertain))
        CatalogService.mark_browse_data_changed(db,connection=conn)
    return stats
