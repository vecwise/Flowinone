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


def benchmark_input(db,mode):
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
        visited = set()
        while version and version not in visited:
            visited.add(version)
            record = read(conn,version)
            version = record.get('previous',{}).get('version')
            for f,old,new in record.get('moves',()):
                if d.old.get(f)==new and not {old,new} & locks:
                    d.old[f]=old
    if CatalogService(db).catalog_revision()!=revision:
        raise ValueError('catalog changed during replay snapshot')
    return d,locks,blocked,confirmed,rejected


def report(db,mode,seed,runs):
    from .album_guards import Guards
    from .album_local import plan
    d,locks,blocked,confirmed,rejected = benchmark_input(db,mode)
    guards = Guards(frozenset(locks),frozenset(rejected))
    full,_ = album_policy.project(d,*album_policy.prepare(d,locks))
    target = plan(d,guards).result
    results = []
    for i in range(seed,seed+runs):
        m,stats,added = replay(d,locks,blocked,confirmed,seed=i,rejected=rejected)
        trial = staged(d,guards,i)
        results.append(dict(seed=i,added=len(added),batches=stats,
            fixed=fixed_pairs(d,full,m,trial,added),
            revised=fixed_pairs(d,target,m,trial,added),
            tuned=compare(d,target,trial,added),**compare(d,full,m,added)))
    return results


def fixed_pairs(d,reference,baseline,trial,added):
    """Keep the v1 denominator even if a later algorithm abstains."""
    from collections import Counter
    from hashlib import sha256
    keys = [{a:face_tuning.primary(v) for a,v in face_tuning.votes(d,m).items()}
            for m in (reference,baseline,trial)]
    ref,old,new = keys
    counts = {k:Counter() for k in ('all','unsigned','mixed','signed')}
    digest = sha256()
    for a,b in combinations(sorted(d.albums),2):
        if not (a in added or b in added) or not d.albums[a].isdisjoint(d.albums[b]):
            continue
        if not (ref[a] and ref[b] and old[a] and old[b]):
            continue
        kind = ('unsigned','mixed','signed')[sum(bool(d.credits.get(i)) for i in (a,b))]
        positive = ref[a]==ref[b]
        before = old[a]==old[b]
        after = bool(new[a] and new[a]==new[b])
        if positive and not before:
            digest.update(repr((a,b)).encode())
        for k in ('all',kind):
            counts[k].update(positive=int(positive),before=int(positive and before),
                kept=int(positive and after),recovered=int(positive and not before and after),
                lost=int(positive and before and not after),extra=int(not positive and after),
                abstained=int(positive and not (new[a] and new[b])))
    return dict(**counts,miss_fingerprint=digest.hexdigest())


def staged(d,guards,seed,steps=4):
    """Replay the worker's actual planner with held-out automatic assignments removed."""
    from .album_local import plan
    order = sorted(d.albums)
    random.Random(seed).shuffle(order)
    start = int(len(order)*.8)
    current = {}
    state = {}
    for i in range(steps+1):
        end = start+(len(order)-start)*i//steps
        albums = {a:d.albums[a] for a in order[:end]}
        ids = {d.faces[p] for pages in albums.values() for p in pages if p in d.faces}
        old = {f:d.old[f] if not i or d.old[f] in guards.frozen else current.get(f) for f in ids}
        trial = plan(replace(d,albums=albums,old=old),guards,state)
        current,state = trial.result,trial.state
    return current
