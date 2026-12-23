"""Aggregate weak-label scores. Every comparison reports coverage and denominators."""
from collections import Counter,defaultdict
from itertools import combinations
from math import comb
from statistics import mean
from hashlib import sha256
import random

from .face_tuning import votes,primary


def _mean(values):
    return round(mean(values),6) if values else None


def interval(values):
    """Person-block bootstrap, descriptive uncertainty, not a biometric accuracy claim."""
    if len(values)<2:
        return None
    rng = random.Random(18)
    scores = sorted(sum(rng.choices(values,k=len(values)))/len(values) for _ in range(1000))
    return [round(scores[i],5) for i in (25,974)]


def folds(sample,k=5):
    # Keep aliases, shared pages and exact duplicate vectors in a single fold.
    links = {}
    def root(x):
        while x in links:
            x = links[x]
        return x
    first = {}
    for a,pages in sorted(sample.albums.items()):
        keys = [('person',n) for n in sample.credits.get(a,())]
        for p in sorted(pages):
            keys.append(('photo',p))
            if p in sample.faces and sample.faces[p] in sample.vectors:
                keys.append(('vector',sha256(sample.vectors[sample.faces[p]]).digest()))
        for key in keys:
            x,y = root(a),root(first.setdefault(key,a))
            if x!=y:
                links[max(x,y)]=min(x,y)
    return {a:int(sha256(root(a).encode()).hexdigest(),16)%k for a in sample.albums}


def evaluate(sample,assignment,*,subset=None,bootstrap=False):
    tally = votes(sample,assignment)
    cases = {a:c for a,c in tally.items() if len(sample.credits.get(a,()))==1
             and sum(c.values())>=2 and (subset is None or a in subset)}
    chosen = {a:primary(c) for a,c in cases.items() if primary(c)}
    counts = Counter()
    by_name = defaultdict(list)
    for a,b in combinations(chosen,2):
        if not sample.albums[a].isdisjoint(sample.albums[b]):
            continue
        positive = sample.credits[a]==sample.credits[b]
        kind = 'same' if positive else 'different'
        match = chosen[a]==chosen[b]
        counts[kind]+=1
        counts[kind+'_primary']+=int(match)
        counts[kind+'_any']+=int(not cases[a].keys().isdisjoint(cases[b]))
        if positive:
            by_name[next(iter(sample.credits[a]))].append(int(match))
    scores = [mean(v) for v in by_name.values()]
    result = dict(albums=len(cases),decided=len(chosen),one=sum(len(c)==1 for c in cases.values()),
        purity_proxy=_mean([max(c.values())/sum(c.values()) for c in cases.values()]),
        within=_mean([sum(comb(n,2) for n in c.values())/comb(sum(c.values()),2) for c in cases.values()]),
        people=len(scores),macro=_mean(scores),perfect=sum(x==1 for x in scores),
        moved=sum(v!=sample.old[f] for f,v in assignment.items()),**counts)
    if bootstrap:
        result['macro_interval']=interval(scores)
    return result


def search(grid, run):
    """Select by person-balanced score under coverage and false-join constraints."""
    trials = [(params,run(**params)) for params in grid]
    if not trials:
        raise ValueError('empty grid')
    base = trials[0][1]
    eligible = [(p,s) for p,s in trials if s['decided']>=base['decided']
                and s.get('different_primary',0)*base.get('different',0)
                <=base.get('different_primary',0)*s.get('different',0)]
    return max(eligible,key=lambda ps:(ps[1]['macro'] or 0, ps[1]['within'] or 0,-ps[1]['moved'])),trials
