"""Offline batch simulation. Never publish assignments from a replay."""
from dataclasses import replace
from itertools import combinations
import random

from . import album_cache, album_incremental, album_linkage, album_policy, face_benchmark, face_tuning


def replay(d,protected,blocked,confirmed,*,seed=42,steps=4,rejected=()):
    order = sorted(d.albums)
    random.Random(seed).shuffle(order)
    start = int(len(order)*.8)
    def subset(end,assignment):
        albums = {a:d.albums[a] for a in order[:end]}
        ids = {d.faces[p] for pages in albums.values() for p in pages if p in d.faces}
        return replace(d,albums=albums,old={f:assignment.get(f) for f in ids})
    base = subset(start,d.old)
    current,_ = album_policy.project(base,*album_policy.prepare(base,protected))
    _,cache,_ = album_cache.summaries(album_cache.eligible(base,set()),{})
    fixed = {f:c for f,c in d.old.items() if c in protected}
    current.update(fixed)
    initial = current.copy()
    counts = []
    for i in range(1,steps+1):
        batch = subset(start+(len(order)-start)*i//steps,current)
        cores,cache,changed = album_cache.summaries(album_cache.eligible(batch,set()),cache)
        links = album_linkage.evidence(batch,cores,8,changed=changed)
        assignments,review = album_incremental.assign(batch,cores,links,blocked=blocked,
                                                      confirmed=confirmed,rejected=rejected)
        album_incremental.duplicates(album_cache.eligible(batch,set()),changed,assignments,blocked,confirmed)
        if current.keys() & assignments.keys() or set(assignments.values()) & blocked:
            raise AssertionError('protected assignment')
        for f,c in batch.old.items():
            if not c:
                current[f] = assignments.get(f,'isolated-'+f)
        counts.append((len(changed),len(assignments),len(review)))
    assert all(current[f]==key for f,key in initial.items())
    return current,counts,set(order[start:])


def compare(d,full,incremental,added):
    primary = [{a:face_tuning.primary(v) for a,v in face_tuning.votes(d,x).items()}
               for x in (full,incremental)]
    common = {a for a in d.albums if all(p[a] for p in primary)}
    compared = different = matched = positive = 0
    for a,b in combinations(common,2):
        if (a in added or b in added) and d.albums[a].isdisjoint(d.albums[b]):
            compared+=1
            positive+=int(primary[0][a]==primary[0][b])
            matched+=int(primary[0][a]==primary[0][b] and primary[1][a]==primary[1][b])
            different+=int((primary[0][a]==primary[0][b])!=(primary[1][a]==primary[1][b]))
    return dict(added_pairs=compared,disagreement=different,positive=positive,matched=matched,
                common=[face_benchmark.evaluate(d,x,subset=common) for x in (full,incremental)],
                scores=[face_benchmark.evaluate(d,x) for x in (full,incremental)])


def report(db,mode,seed,runs):
    from .album_rollout import head, read
    from .browse import CatalogService
    revision = CatalogService(db).catalog_revision()
    d = face_tuning.snapshot(db,mode)
    with db.engine.connect() as conn:
        locks = album_policy.protected(conn,mode)
        blocked,confirmed = album_policy.constraints(conn,mode)
        prefix = 'dir-people-'+mode+'-'
        rejected = {(a,t[len(prefix):]) for a,t in conn.exec_driver_sql(
            "SELECT item_id,target FROM person_work_suggestions WHERE status='rejected'")
            if t.startswith(prefix)}
        # Reconstruct the pre-rollout baseline in memory, never overwrite later edits.
        version = head(conn,mode).get('version')
        if version:
            for f,old,new in read(conn,version)['moves']:
                if d.old.get(f)==new and not {old,new} & locks:
                    d.old[f]=old
    if CatalogService(db).catalog_revision()!=revision:
        raise ValueError('catalog changed during replay snapshot')
    full,_ = album_policy.project(d,*album_policy.prepare(d,locks))
    results = []
    for i in range(seed,seed+runs):
        m,stats,added = replay(d,locks,blocked,confirmed,seed=i,rejected=rejected)
        results.append(dict(seed=i,added=len(added),batches=stats,**compare(d,full,m,added)))
    return results
