"""Compare distinct work pairs without loading images or changing clusters."""
from collections import defaultdict
from itertools import combinations

from .face_clusters import observations
from .face_matching import _parents
from .home_scope import browse_scope
from .person_suggestions import _pairs


def coverage(db, mode):
    visible, edges = browse_scope(db, mode, ('eagle',))
    parents = _parents(edges, visible)
    current = defaultdict(lambda: defaultdict(set))
    legacy = defaultdict(set)
    with db.engine.connect() as conn:
        library = conn.exec_driver_sql(
            "SELECT source_signature FROM catalog_sync_state WHERE source_kind='eagle'").scalar()
        if not library or not visible:
            raise ValueError('找不到此模式可用的 Eagle 作品。')
        for face in observations(conn,mode,visible):
            if face.cluster and not face.excluded:
                for work in parents.get(face.item_id) or [face.item_id]:
                    current[visible[work]['item_type']][face.cluster].add(work)
        for left, right, evidence in _pairs(conn,library,visible):
            if left < right:
                legacy[evidence['kind']].add((left,right))
    report = {}
    for kind in ('album','video'):
        old = legacy[kind]
        new = {pair for works in current[kind].values() for pair in combinations(sorted(works),2)}
        report[kind] = dict(legacy=len(old), shared=len(new), overlap=len(old & new),
                            legacy_only=len(old-new), shared_only=len(new-old))
    return report
