"""Cross-album consensus. No graph edge may act as a single-link bridge."""
from itertools import combinations, product


def evidence(d,cores,limit=5,floor=.35,*,changed=None):
    """Return (center cosine, bottleneck cosine of 2/3 independent matches)."""
    import numpy as np
    if not cores:
        return {}
    names = sorted(cores)
    centers = np.stack([cores[a].center for a in names])
    reps = {a:np.stack([d.vectors[i] for i in cores[a].representatives[:limit]]) for a in names}
    edges = {}
    indices = [i for i,a in enumerate(names) if changed is None or a in changed]
    for start in range(0,len(indices),256):
        sims = centers[indices[start:start+256]] @ centers.T
        for i,j in zip(*np.where(sims>=floor)):
            a,b = names[indices[start+i]],names[j]
            if a==b or (a>b and (changed is None or b in changed)):
                continue
            a,b = sorted((a,b))
            if not d.albums[a].isdisjoint(d.albums[b]):
                continue
            scores = reps[a] @ reps[b].T
            # Greedy disjoint pairs: one portrait cannot vote repeatedly.
            values = []
            for _ in range(3):
                x,y = np.unravel_index(scores.argmax(),scores.shape)
                values.append(float(scores[x,y]))
                scores[x,:] = -2
                scores[:,y] = -2
            edges[a,b] = (float(sims[i,j]),*values[1:])
    return edges


def partition(cores,edges,threshold=.6,support=2,*,boundary=None,priority=None):
    if support not in (2,3):
        raise ValueError('support must be 2 or 3')
    groups = {a:{a} for a in cores}
    allowed = set()
    for (a,b),values in edges.items():
        cut = threshold if boundary is None else boundary(a,b,threshold)
        if cut is not None and values[0]>=cut and values[support-1]>=cut-.10:
            allowed.add((a,b))
    for a,b in sorted(allowed,key=lambda pair:(0 if priority is None else priority(*pair),-edges[pair][0],pair)):
        left,right = groups[a],groups[b]
        if left is right:
            continue
        if all(tuple(sorted(pair)) in allowed for pair in product(left,right)):
            united = left | right
            for i in united:
                groups[i] = united
    return [sorted(group) for a,group in sorted(groups.items()) if a==min(group)]


def masked_retrieval(d,cores,edges,threshold=.60,support=2):
    """Blind pair retrieval. Evidence and ranking use no ID, group, label or tag."""
    positives = matched = negatives = false = 0
    for a,b in combinations(sorted(cores),2):
        if len(d.credits.get(a,()))!=1 or len(d.credits.get(b,()))!=1:
            continue
        if not d.albums[a].isdisjoint(d.albums[b]):
            continue
        e = edges.get((a,b))
        hit = bool(e and e[0]>=threshold and e[support-1]>=threshold-.10)
        if d.credits[a]==d.credits[b]:
            positives+=1
            matched+=int(hit)
        else:
            negatives+=1
            false+=int(hit)
    return dict(same=positives,hits=matched,different=negatives,cross=false)
