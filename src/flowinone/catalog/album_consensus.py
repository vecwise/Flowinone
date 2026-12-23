"""Build local album hypotheses from single-subject pages only."""
from dataclasses import dataclass
from collections import Counter


@dataclass
class Core:
    album: str
    faces: tuple
    center: object
    representatives: tuple
    confidence: float


def core(d,album,threshold=.45,limit=5,margin=.05):
    """A dense mode and independent votes. No single-link chaining."""
    import numpy as np

    ids = sorted((d.faces[p] for p in d.albums[album] if p in d.faces),
                 key=lambda f:(-d.quality[f],f))
    if len(ids)<2:
        return None
    vectors = np.stack([d.vectors[i] for i in ids])
    # Bounded anchor sample across quality levels for very large albums.
    candidates = np.linspace(0,len(ids)-1,min(256,len(ids)),dtype=int)
    scores = vectors[candidates] @ vectors.T
    independent = []
    for j,i in enumerate(candidates):
        if independent and scores[j,candidates[independent]].max()>=.985:
            continue
        independent.append(j)
    if len(independent)<2:
        return None
    anchors = candidates[independent]
    sim = scores[independent][:,anchors]
    mass = (sim>=threshold).sum(axis=1)
    best = int(np.argmax(mass))
    if mass[best]<2:
        return None
    rival = int(mass[sim[best]<threshold-.10].max(initial=0))
    confidence = (mass[best]-rival)/len(anchors)
    if confidence<margin:
        return None
    support = anchors[sim[best]>=threshold]
    center = vectors[support].mean(axis=0)
    center /= np.linalg.norm(center)
    strength = vectors @ center
    # Every accepted page must agree with the center and two different views.
    # At least one view is independent even for a representative itself.
    agreement = (scores[np.array(independent)[sim[best]>=threshold]]>=threshold-.05).sum(axis=0)
    keep = (strength>=threshold) & (agreement>=2)
    support = [int(i) for i in support if keep[i]]
    if len(support)<2:
        return None
    reps = [max(support,key=lambda i:strength[i])]
    while len(reps)<min(limit,len(support)):
        available = [i for i in support if i not in reps]
        diversity = (vectors[available] @ vectors[reps].T).max(axis=1)
        reps.append(available[int(np.argmax(strength[available]-.65*diversity))])
    return Core(album,tuple(ids[i] for i in np.flatnonzero(keep)),center,
                tuple(ids[i] for i in reps),float(confidence))


def cores(d,**options):
    return {a:group for a in sorted(d.albums) if (group:=core(d,a,**options))}


def local_projection(d,groups):
    """Ablation only. Do not publish raw hypotheses."""
    assignments = dict(d.old)
    usage = Counter(f for g in groups.values() for f in g.faces)
    for g in groups.values():
        target = Counter(d.old[f] for f in g.faces).most_common(1)[0][0]
        for f in g.faces:
            if usage[f]==1:
                assignments[f]=target
    return assignments
