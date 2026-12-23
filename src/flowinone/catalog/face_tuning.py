"""Album tuning uses immutable observations. Credits are weak labels, never ground truth."""
from collections import Counter, defaultdict
from dataclasses import dataclass
from itertools import combinations
from math import comb

from sqlalchemy import text

from .aliases import AliasMap
from .directories import _links
from .face_index import LIVE, MODEL
from .home_scope import browse_scope


@dataclass
class Sample:
    albums: dict      # album -> distinct visible photos
    credits: dict     # item -> canonical directory refs
    faces: dict       # photo -> single-subject observation
    old: dict         # observation -> stored cluster
    vectors: dict
    quality: dict


def snapshot(db, mode):
    visible, edges = browse_scope(db,mode,('eagle',))
    with db.engine.connect() as conn:
        return read_sample(conn,mode,visible,edges)


def read_sample(conn,mode,visible,edges,*,vectors=True,pending=False):
    albums = {i:set() for i,v in visible.items() if v['item_type']=='album'}
    for a,p in edges:
        if a in albums and p in visible and visible[p]['item_type']=='image':
            albums[a].add(p)
    pages = set().union(*albums.values())
    names = defaultdict(set)
    for ref,_,item in _links(conn,'people',mode,AliasMap(conn)):
        if item in visible:
            names[item].add(ref)
    return collect(conn,mode,albums,pages,dict(names),vectors,pending)


def collect(conn,mode,albums,pages,names,vectors,pending=False):
    sql = 'SELECT f.id,f.item_id,m.cluster,f.quality' + (',f.embedding' if vectors else '')
    sql += LIVE.replace(' JOIN face_scan_inputs',' JOIN face_members m ON m.face=f.id AND m.mode=:mode JOIN face_scan_inputs')
    if pending:
        sql = sql.replace(' JOIN face_members m',' LEFT JOIN face_members m')
    sql += ' AND f.single_subject AND NOT coalesce(m.excluded,0) AND i.item_type=:image ORDER BY f.quality DESC,f.id'
    photos, old, features, quality = {}, {}, {}, {}
    for row in conn.execute(text(sql),dict(mode=mode,model=MODEL,image="image")):
        if row.item_id not in pages or row.item_id in photos:
            continue
        if vectors:
            import numpy as np
            vector = np.frombuffer(row.embedding,'<f4')
            if not np.isfinite(vector).all() or abs(float(vector@vector)-1)>.01:
                raise ValueError('人臉向量未正規化')
            features[row.id] = vector
        photos[row.item_id] = row.id
        old[row.id] = row.cluster
        quality[row.id] = row.quality
    return Sample(albums,names,photos,old,features,quality)


def votes(d, assignment):
    return {a:Counter(assignment[d.faces[p]] for p in pages if p in d.faces)
            for a,pages in d.albums.items()}


def primary(counts):
    if sum(counts.values())<2:
        return None
    top = counts.most_common(2)
    if len(top)==2 and top[0][1]==top[1][1]:
        return None
    return top[0][0]


def fragmented(d):
    """Same credit, distinct primary groups. Offer one face per album for review."""
    by_name = defaultdict(list)
    for a,counts in votes(d,d.old).items():
        group = primary(counts)
        names = d.credits.get(a,())
        if group and len(names)==1:
            face = max((d.faces[p] for p in d.albums[a] if p in d.faces and d.old[d.faces[p]]==group),
                       key=lambda f:(d.quality[f],f))
            by_name[next(iter(names))].append((a,face))
    return [(left,right) for name in sorted(by_name)
            for left,right in combinations(sorted(by_name[name]),2)
            if d.old[left[1]]!=d.old[right[1]] and d.albums[left[0]].isdisjoint(d.albums[right[0]])]


def audit(d,assignment):
    """Rank mixed primary clusters. Repeated pages and ties cannot vote twice."""
    grouped = defaultdict(dict)
    for a,counts in votes(d,assignment).items():
        group = primary(counts)
        names = d.credits.get(a,())
        if group and len(names)==1:
            grouped[group][a] = next(iter(names))
    results = {}
    for key,by_album in grouped.items():
        pairs = sum(1 for a,b in combinations(by_album,2) if by_album[a]!=by_album[b]
                    and d.albums[a].isdisjoint(d.albums[b]))
        if pairs:
            results[key] = dict(pairs=pairs,albums=len(by_album),names=len(set(by_album.values())))
    return dict(sorted(results.items(),key=lambda r:-r[1]['pairs']))
