"""Conservative projection of album hypotheses onto shared image face IDs."""
from collections import Counter
from dataclasses import replace
from hashlib import sha256

from . import album_consensus, album_linkage


def protected(conn, mode):
    # Freeze both ends of every manual relation, including implicit references.
    sql = """
        SELECT id FROM face_clusters WHERE mode=:mode AND (label<>'' OR target<>'' OR cover IS NOT NULL)
        UNION SELECT cluster FROM face_members WHERE mode=:mode AND
          (pinned OR excluded OR face IN (SELECT face_id FROM person_face_references
              UNION SELECT face_id FROM person_face_covers))
        UNION SELECT a FROM face_separations WHERE mode=:mode
        UNION SELECT b FROM face_separations WHERE mode=:mode
        UNION SELECT cluster FROM face_reviews WHERE mode=:mode
        UNION SELECT cluster FROM face_identity_decisions WHERE mode=:mode
        UNION SELECT cluster FROM face_disputes WHERE mode=:mode
        UNION SELECT json_extract(details,'$.cluster') FROM face_decision_log WHERE mode=:mode
    """
    return set(conn.exec_driver_sql(sql,dict(mode=mode)).scalars()) - {None}


def prepare(d,locked,*,local=.40,limit=8,margin=.05):
    usage = Counter(p for pages in d.albums.values() for p in pages)
    albums = {}
    for a,pages in d.albums.items():
        names = d.credits.get(a,set())
        if len(names)>1:
            continue
        albums[a] = {p for p in pages if usage[p]==1 and p in d.faces
                     and d.old[d.faces[p]] not in locked
                     and d.credits.get(p,set()) <= names}
    groups = album_consensus.cores(replace(d,albums=albums),threshold=local,limit=limit,margin=margin)
    return groups, album_linkage.evidence(d,groups,limit)


def project(d,groups,edges,*,threshold=.60,bonus=.05,support=2):
    def name(a):
        return d.credits.get(a,set())

    def boundary(a,b,cut):
        if name(a) and name(b):
            return max(.45,cut-bonus) if name(a)==name(b) else None
        return cut

    pending = [(a,b) for (a,b),(center,two,three) in edges.items()
               if boundary(a,b,threshold) is None and center>=threshold
               and (two if support==2 else three)>=threshold-.10]
    parts = album_linkage.partition(groups,edges,threshold,support,boundary=boundary,
        priority=lambda a,b: 0 if name(a) and name(b) else 1)
    # Preserve the most-supported old URL where possible. A group cannot be
    # reused by two disconnected components, even via an unsigned album.
    result = d.old.copy()
    claimed = set()
    components = [sorted(f for a in part for f in groups[a].faces) for part in parts]
    for faces in sorted(components,key=lambda fs:(-len(fs),fs[0])):
        counts = Counter(d.old[f] for f in faces)
        dest = next((key for key,_ in counts.most_common() if key not in claimed),None)
        if dest is None:
            dest = sha256(('album-v1:'+','.join(faces)).encode()).hexdigest()[:32]
            if dest in claimed or dest in d.old.values():
                raise ValueError('group ID collision')
        claimed.add(dest)
        for f in faces:
            result[f] = dest
    return result,pending
