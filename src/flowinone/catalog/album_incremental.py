"""Only assign new observations. Old groups may vote but cannot merge or split."""
from collections import Counter, defaultdict
from itertools import product

from src.flowinone.identifiers import new_id
from . import album_policy


def anchor(d,group):
    counts = Counter(d.old[f] for f in group.faces if d.old[f])
    if not counts:
        return None
    key,n = counts.most_common(1)[0]
    return key if n*2>sum(counts.values()) else None


def assign(d,groups,edges,*,blocked=(),confirmed=None,rejected=()):
    confirmed = confirmed or {}
    old = defaultdict(list)
    fresh = {}
    members,review = {},[]
    for a,g in groups.items():
        key = anchor(d,g)
        if key:
            old[key].append(a)
        if all(not d.old[f] for f in g.faces):
            fresh[a] = g
        elif any(not d.old[f] for f in g.faces):
            # Extensions must agree with the existing local consensus.
            if key and key not in blocked and key not in confirmed:
                members.update((f,key) for f in g.faces if not d.old[f])
            else:
                review.append(a)
    # Resolve signed batches before unsigned ones, so a new unsigned neighbor
    # cannot veto an otherwise unambiguous match to a signed existing group.
    parts = []
    for signed in (True,False):
        eligible = {a:g for a,g in fresh.items() if bool(d.credits.get(a))==signed}
        local = {pair:e for pair,e in edges.items() if all(a in eligible for a in pair)}
        parts.extend(album_policy.components(d,eligible,local)[0])
    candidates = defaultdict(set)
    keys = {a:k for k,albums in old.items() for a in albums}
    for a,b in edges:
        if a in keys:
            candidates[b].add(keys[a])
        if b in keys:
            candidates[a].add(keys[b])
    neighbors = defaultdict(set)
    for a,b in edges:
        neighbors[a].add(b)
        neighbors[b].add(a)
    for part in parts:
        ranked = []
        conflict = False
        for key in sorted(set.union(*(candidates[a] for a in part))):
            scores = []
            for a,b in product(part,old[key]):
                center,two,_ = edges.get(tuple(sorted((a,b))),(-2,-2,-2))
                x,y = d.credits.get(a,set()),d.credits.get(b,set())
                cut = album_policy.cutoff(x,y,.60,.05)
                if key in blocked or cut is None:
                    conflict |= center>=.60 and two>=.50
                    break
                if key in confirmed:
                    if (a,confirmed[key]) in rejected or (x and x!={confirmed[key]}):
                        conflict = True
                        break
                    cut = .72
                if any((a,t) in rejected for t in y):
                    conflict = True
                    break
                if center<cut or two<cut-.10:
                    break
                scores.append(center + (.05 if x and x==y else 0))
            else:
                preferred = any(d.credits.get(a) and d.credits[a]==d.credits.get(b)
                                for a,b in product(part,old[key]))
                # Every link already passed. Rank by three independent album
                # neighbors per query, not the weakest outlier of a large group.
                width = len(old[key])
                strongest = [sorted(scores[i:i+width],reverse=True)[:3]
                             for i in range(0,len(scores),width)]
                strength = min(sum(vals)/len(vals) for vals in strongest)
                ranked.append((preferred,strength,key))
        ranked.sort(reverse=True)
        ambiguous = len(ranked)>1 and ranked[0][0]==ranked[1][0] and ranked[0][1]-ranked[1][1]<.05
        if ambiguous or (not ranked and conflict):
            review.extend(part)
        dest = ranked[0][2] if ranked and not ambiguous else new_id()
        for a in part:
            members.update((f,dest) for f in groups[a].faces)
            # Do not let two incompatible batches enter via the same anchor.
            old[dest].append(a)
            for b in neighbors[a]:
                candidates[b].add(dest)
    return members,review


def duplicates(local,changed,members,blocked,confirmed):
    """A repeated page can share its local group but cannot vote twice across albums."""
    for a in sorted(changed & local.albums.keys()):
        buckets = defaultdict(list)
        for p in sorted(local.albums[a]):
            f = local.faces[p]
            buckets[local.vectors[f].tobytes()].append(f)
        for faces in buckets.values():
            if len(faces)<2:
                continue
            assigned = {local.old[f] or members.get(f) for f in faces}-{None}
            if len(assigned)>1 or assigned & (set(blocked)|set(confirmed)):
                continue
            key = next(iter(assigned),None) or new_id()
            for f in faces:
                if not local.old[f]:
                    members.setdefault(f,key)
