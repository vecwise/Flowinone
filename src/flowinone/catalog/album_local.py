"""Repartition only connected automatic album evidence, never manual groups."""
from collections import defaultdict,Counter
from dataclasses import dataclass
from itertools import chain

from src.flowinone.identifiers import new_id
from . import album_cache,album_linkage,album_policy,album_incremental


@dataclass
class Plan:
    result: dict
    state: dict
    moves: list
    added: dict
    affected: set


def closure(changed,links,groups,d):
    graph = defaultdict(set)
    for (a,b),(center,two,_) in links:
        if center>=.55 and two>=.45:
            graph[a].add(b)
            graph[b].add(a)
    # Include owners of the same automatic group when it must split.
    first = {}
    for a,g in groups.items():
        for f in g.faces:
            k = d.old[f]
            if k:
                b = first.setdefault(k,a)
                graph[a].add(b)
                graph[b].add(a)
    seen = set(changed)
    queue = list(seen)
    while queue:
        for b in graph[queue.pop()]-seen:
            seen.add(b)
            queue.append(b)
    return seen & groups.keys()


def assign_parts(old,groups,parts):
    result = old.copy()
    claimed = set()
    batches = [sorted(f for a in part for f in groups[a].faces) for part in parts]
    for faces in sorted(batches,key=lambda fs:(-len(fs),fs[0])):
        counts = Counter(old[f] for f in faces if old[f])
        dest = next((k for k,_ in counts.most_common() if k not in claimed),None) or new_id()
        claimed.add(dest)
        for f in faces:
            result[f] = dest
    return result


def plan(d,guards,previous=None,load=None):
    local,aliases = album_cache.canonical(d,guards)
    previous = previous or {}
    token = guards.token()
    if previous.get('version')!='local-v2':
        previous = {}
    pending = {f for f,k in d.old.items() if not k}
    cached = previous.get('albums',{})
    # Invalidate only the titles whose decisions changed. A lock on a remote
    # group cannot cause unrelated automatic memberships to be rewritten.
    denied = defaultdict(list)
    for a,t in sorted(guards.rejected):
        denied[a].append(t)
    masks = {a:[sorted(f for p in pages if (f:=d.faces.get(p)) and d.old[f] in guards.frozen),
                sorted(t for title in aliases.get(a,()) for t in denied[title])]
             for a,pages in d.albums.items()}
    cached = {a:v for a,v in cached.items() if a not in masks or
              (v.get('mask')==masks[a] and not any(d.faces[p] in pending for p in local.albums[a]))}
    groups,cache,changed = album_cache.summaries(local,cached,load,split=True)
    for a in changed & cache.keys():
        cache[a]['mask'] = masks[a]
    if not changed and not pending and previous:
        return Plan(d.old,previous,[],{},set())
    old = {(a,b):tuple(scores) for a,b,scores in previous.get('links',())}
    links = {k:v for k,v in old.items() if changed.isdisjoint(k)}
    links.update(album_linkage.evidence(local,groups,8,changed=changed))
    affected = closure(changed,chain(old.items(),links.items()),groups,d)
    subset = {a:groups[a] for a in sorted(affected)}
    allowed = {k:s for k,s in links.items() if set(k)<=affected and
               not any(t in local.credits.get(other,set()) for owner,other in (k,k[::-1])
                       for t in masks[owner][1])}
    parts,_ = album_policy.components(local,subset,allowed)
    result = assign_parts(d.old,groups,parts)
    touched = {f for a in affected for f in groups[a].faces}
    for a in changed & cache.keys():
        entry = cache[a]
        secondary = entry.get('secondary') or ()
        if secondary and all(f in pending for f in secondary):
            key = new_id()
            result.update((f,key) for f in secondary)
    added = {f:result[f] for f in pending if result[f]}
    album_incremental.duplicates(local,changed,added,guards.frozen,{})
    for f in pending:
        result[f] = added.get(f) or new_id()
    moves,added = guards.changes(d,result,touched)
    for a in affected:
        cache[a]['decision'] = 'local'
    state = dict(version='local-v2',guard=token,albums=cache,links=[[a,b,v] for (a,b),v in sorted(links.items())],
                 changed=len(changed),affected=len(affected))
    state.update(review(d,local,groups,links,cache,result,guards,load))
    return Plan(result,state,moves,added,affected)


def review(d,local,groups,links,cache,result,guards,load):
    """Reconstruct missing representatives for review only, never as merge votes."""
    from .album_consensus import core
    views = groups.copy()
    missing = {a for a in d.albums.keys()-groups.keys() if len(d.credits.get(a,()))<=1
               and any(p in d.faces and d.old[d.faces[p]] in guards.frozen for p in d.albums[a])}
    if load and missing:
        needed = {d.faces[p] for a in missing for p in d.albums[a] if p in d.faces}
        needed.update(f for g in groups.values() for f in g.representatives)
        load(needed-d.vectors.keys())
    for a in missing:
        if g:=core(d,a,.40,8):
            views[a] = g
    candidates = links.copy()
    if missing:
        candidates.update(album_linkage.evidence(d,views,8,changed=missing))
    pairs,uncertain = [],[]
    for (a,b),(center,two,_) in sorted(candidates.items(),key=lambda kv:(-kv[1][0],kv[0])):
        if center<.60 or two<.50:
            continue
        pair = [(i,views[i].representatives[0]) for i in (a,b)]
        x,y = (d.credits.get(i,set()) for i in (a,b))
        if x and y and x!=y:
            pairs.append(pair)
        elif (center>=.80 and two>=.70 and guards.permits(local,a,b)
              and result[pair[0][1]]!=result[pair[1][1]]):
            uncertain.append(pair)
    secondary = [[(a,groups[a].representatives[0]),(a,v['secondary'][0])]
                 for a,v in sorted(cache.items()) if v.get('secondary')]
    return dict(pairs=pairs,uncertain=uncertain,secondary=secondary)
