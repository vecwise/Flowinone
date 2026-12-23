"""Versioned Eagle album summaries. Store face IDs, never copies of the crops."""
from collections import Counter
from dataclasses import replace
from hashlib import sha256
import json

from .album_consensus import Core, core
from .face_index import MODEL

VERSION = 'consensus-40-8-05/v1'


def eligible(d, locked):
    usage = Counter(p for pages in d.albums.values() for p in pages)
    albums = {}
    for a,pages in d.albums.items():
        names = d.credits.get(a,set())
        albums[a] = {p for p in pages if len(names)<=1 and usage[p]==1 and p in d.faces
                     and d.old[d.faces[p]] not in locked and d.credits.get(p,set()) <= names}
    return replace(d,albums=albums)


def fingerprint(d,a):
    pages = [(p,d.faces[p],d.quality[d.faces[p]]) for p in sorted(d.albums[a])]
    return sha256(json.dumps([VERSION,MODEL,sorted(d.credits.get(a,())),pages]).encode()).hexdigest()


def summaries(d,previous,load=None):
    """Load vectors only for changed pages and cached representatives."""
    import numpy as np
    result, cache = {}, {}
    changed = set(previous)-set(d.albums)
    needed = set()
    for a in sorted(d.albums):
        key = fingerprint(d,a)
        entry = previous.get(a,{})
        if entry.get('fingerprint')!=key:
            changed.add(a)
            entry = dict(fingerprint=key)
            needed.update(d.faces[p] for p in d.albums[a])
        elif 'center' in entry:
            result[a] = Core(a,tuple(entry['faces']),np.asarray(entry['center'],dtype=np.float32),
                             tuple(entry['representatives']),entry['confidence'])
            needed.update(entry['representatives'])
        cache[a] = entry
    if load and changed:
        load(needed)
    for a in sorted(changed & d.albums.keys()):
        group = core(d,a,threshold=.40,limit=8)
        if group:
            result[a] = group
            cache[a].update(faces=group.faces,center=group.center.tolist(),
                            representatives=group.representatives,confidence=group.confidence)
    return result,cache,changed
