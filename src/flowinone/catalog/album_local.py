"""Repartition only connected automatic album evidence, never manual groups."""
from collections import defaultdict,Counter
from dataclasses import dataclass,replace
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
    if previous.get('guard')!=token:
        previous = {}
    pending = {f for f,k in d.old.items() if not k}
    cached = previous.get('albums',{})
    if pending:
        cached = {a:v for a,v in cached.items() if not any(
            d.faces[p] in pending for p in local.albums.get(a,()))}
    groups,cache,changed = album_cache.summaries(local,cached,load,split=True)
    if not changed and not pending and previous:
        return Plan(d.old,previous,[],{},set())
    old = {(a,b):tuple(scores) for a,b,scores in previous.get('links',())}
    links = {k:v for k,v in old.items() if changed.isdisjoint(k)}
    links.update(album_linkage.evidence(d,groups,8,changed=changed))
    affected = closure(changed,chain(old.items(),links.items()),groups,d)
    subset = {a:groups[a] for a in sorted(affected)}
    allowed = {k:s for k,s in links.items() if set(k)<=affected and
               all(guards.permits(local,a,b) for a in aliases[k[0]] for b in aliases[k[1]])}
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
    state = dict(guard=token,albums=cache,links=[[a,b,v] for (a,b),v in sorted(links.items())],
                 changed=len(changed),affected=len(affected))
    return Plan(result,state,moves,added,affected)
