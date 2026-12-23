"""Conservative projection of album hypotheses onto shared image face IDs."""
from collections import Counter
from .album_cache import eligible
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
        UNION SELECT json_extract(details,'$.cluster') FROM face_decision_log WHERE mode=:mode AND action NOT IN ('lock','unlock')
    """
    return locks(conn,mode) | (set(conn.exec_driver_sql(sql,dict(mode=mode)).scalars()) - {None})


def prepare(d,locked,*,local=.40,limit=8,margin=.05):
    groups = album_consensus.cores(eligible(d,locked),threshold=local,limit=limit,margin=margin)
    return groups, album_linkage.evidence(d,groups,limit)


def cutoff(left,right,cut,bonus):
    if left and right:
        return max(.45,cut-bonus) if left==right else None
    return cut


def components(d,groups,edges,*,threshold=.60,bonus=.05,support=2):
    def name(a):
        return d.credits.get(a,set())

    def boundary(a,b,cut):
        return cutoff(name(a),name(b),cut,bonus)

    pending = [(a,b) for (a,b),(center,two,three) in edges.items()
               if boundary(a,b,threshold) is None and center>=threshold
               and (two if support==2 else three)>=threshold-.10]
    parts = album_linkage.partition(groups,edges,threshold,support,boundary=boundary,
        priority=lambda a,b: 0 if name(a) and name(b) else 1)
    return parts,pending


def project(d,groups,edges,**options):
    parts,pending = components(d,groups,edges,**options)
    # Preserve the most-supported old URL where possible. A group cannot be
    # reused by two disconnected components, even via an unsigned album.
    result = d.old.copy()
    claimed = set()
    batches = [sorted(f for a in part for f in groups[a].faces) for part in parts]
    for faces in sorted(batches,key=lambda fs:(-len(fs),fs[0])):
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


def locks(conn,mode):
    actions = dict(conn.exec_driver_sql("""SELECT json_extract(details,'$.cluster'),action
        FROM face_decision_log WHERE mode=? AND action IN ('lock','unlock') ORDER BY id""",(mode,)).all())
    return {k for k,v in actions.items() if v=='lock'}


def constraints(conn,mode):
    """Only explicitly linked identities may accept stricter multi-view matches."""
    prefix = 'dir-people-'+mode+'-'
    targets = {k:t[len(prefix):] for k,t in conn.exec_driver_sql(
        'SELECT id,target FROM face_clusters WHERE mode=?',(mode,)) if t.startswith(prefix)}
    hard = locks(conn,mode) | set(conn.exec_driver_sql("""
        SELECT cluster FROM face_members WHERE mode=:mode AND excluded
        UNION SELECT a FROM face_separations WHERE mode=:mode
        UNION SELECT b FROM face_separations WHERE mode=:mode
        UNION SELECT cluster FROM face_identity_decisions WHERE mode=:mode AND decision='rejected'
        UNION SELECT cluster FROM face_disputes WHERE mode=:mode
        UNION SELECT m.cluster FROM face_members m JOIN face_clusters c ON c.mode=m.mode AND c.id=m.cluster
          JOIN person_face_references r ON r.face_id=m.face WHERE m.mode=:mode AND r.target<>c.target
    """,dict(mode=mode)).scalars())
    return (protected(conn,mode)-targets.keys()) | hard, {k:t for k,t in targets.items() if k not in hard}
