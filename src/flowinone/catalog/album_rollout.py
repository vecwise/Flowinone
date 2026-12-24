"""Versioned, explicit Eagle album regrouping. Scans stay incremental."""
from collections import Counter, defaultdict
from contextlib import contextmanager
from hashlib import sha256
import json

from src.flowinone.identifiers import new_id, utc_now_text
from src.flowinone.resource_library.database import backup_database
from . import face_benchmark, face_tuning, album_policy, album_linkage
from .browse import CatalogService
from .user_state import user_state_transaction


def read(conn,key):
    raw = conn.exec_driver_sql('SELECT metadata_json FROM runtime_state WHERE component=?',(key,)).scalar()
    return json.loads(raw) if raw else {}


def head(conn,mode):
    return read(conn,'album-grouping:'+mode)


def save(conn,key,data):
    conn.exec_driver_sql("""INSERT INTO runtime_state(component,heartbeat_at,metadata_json)
        VALUES(?,?,?) ON CONFLICT(component) DO UPDATE SET heartbeat_at=excluded.heartbeat_at,
        metadata_json=excluded.metadata_json""",(key,utc_now_text(),json.dumps(data)))


def signature(conn,mode):
    digest = sha256()
    for row in conn.exec_driver_sql("""SELECT face,cluster,pinned,excluded FROM face_members
        WHERE mode=? ORDER BY face""",(mode,)):
        digest.update(repr(tuple(row)).encode())
    return digest.hexdigest()


def preview(db,mode):
    revision = CatalogService(db).catalog_revision()
    with db.engine.connect() as conn:
        from .album_guards import Guards
        guards = Guards.read(conn,mode)
        locked = guards.frozen
        library = conn.exec_driver_sql("SELECT source_signature FROM catalog_sync_state WHERE source_kind='eagle'").scalar()
        before = signature(conn,mode)
    d = face_tuning.snapshot(db,mode)
    from .album_local import plan
    proposal = plan(d,guards)
    dest,pairs = proposal.result,proposal.state['pairs']
    moves = sorted((f,c,dest[f]) for f,c in d.old.items() if dest[f]!=c)
    old,new = (face_benchmark.evaluate(d,x,bootstrap=True) for x in (d.old,dest))
    common = set.intersection(*[{a for a,v in face_tuning.votes(d,x).items() if face_tuning.primary(v)}
                                for x in (d.old,dest)])
    transitions = defaultdict(set)
    sources = defaultdict(set)
    for f,c in d.old.items():
        transitions[c].add(dest[f])
        sources[dest[f]].add(c)
    from .album_consensus import cores
    blind = cores(d,threshold=.40,limit=8)
    folds = face_benchmark.folds(d)
    strata = []
    for index in range(5):
        subset = {a for a in folds if folds[a]==index}
        strata.append([face_benchmark.evaluate(d,x,subset=subset) for x in (d.old,dest)])
    report = dict(folds=strata,old=old,new=new,common=[face_benchmark.evaluate(d,x,subset=common) for x in (d.old,dest)],
        review=len(pairs),splits=sum(len(v)>1 for v in transitions.values()),
        joins=sum(len(v)>1 for v in sources.values()),locked=len(locked),
        masked=album_linkage.masked_retrieval(d,blind,album_linkage.evidence(d,blind,8)))
    return dict(mode=mode,revision=revision,before=before,moves=moves,report=report,
                pairs=pairs,cache=proposal.state,component='album-cache:'+mode+':'+str(library),
                created=sorted(set(dest.values())-set(d.old.values())))


def validate(report):
    a,b = report['old'],report['new']
    if (b['decided']<a['decided'] or (b['within'] or 0)<(a['within'] or 0)
        or (b['macro'] or 0)<(a['macro'] or 0)
        or b.get('different_primary',0)*a.get('different',0)>a.get('different_primary',0)*b.get('different',0)):
        raise ValueError('validation regression')


def change(conn,mode,moves):
    frozen = album_policy.protected(conn,mode)
    if any(a in frozen or b in frozen for _,a,b in moves):
        raise ValueError('manual group protected')
    result = conn.exec_driver_sql("""UPDATE face_members SET cluster=? WHERE mode=? AND face=?
        AND cluster=? AND NOT pinned AND NOT excluded""",[(b,mode,f,a) for f,a,b in moves])
    if result.rowcount!=len(moves):
        raise ValueError('stale members')


@contextmanager
def _manual_grouping_transaction(db):
    """Lock before validation and commit the grouping with one browse revision."""
    with user_state_transaction(db) as conn:
        conn.exec_driver_sql('BEGIN IMMEDIATE')
        yield conn


def publish(db,plan):
    validate(plan['report'])
    mode,moves = plan['mode'],plan['moves']
    if not moves:
        return
    with _manual_grouping_transaction(db) as conn:
        if CatalogService(db).catalog_revision()!=plan['revision'] or signature(conn,mode)!=plan['before']:
            raise ValueError('catalog changed, rerun preview')
        install(conn,plan)


def install(conn,plan):
    mode,moves = plan['mode'],plan['moves']
    plan = plan.copy()
    if 'cache' in plan:
        from .album_guards import Guards
        if plan['cache']['guard']!=Guards.read(conn,mode).token():
            raise ValueError('manual decisions changed')
    if 'cache' in plan:
        cache = plan.pop('cache')
        save(conn,plan['component'],cache)
    if not moves and not plan.get('added'):
        return
    previous = head(conn,mode)
    if plan['created']:
        conn.exec_driver_sql('INSERT INTO face_clusters(mode,id) VALUES(?,?)',
                             [(mode,k) for k in plan['created']])
    if moves:
        change(conn,mode,moves)
    added = plan.get('added',{})
    if added:
        conn.exec_driver_sql('INSERT INTO face_members(mode,face,cluster) VALUES(?,?,?)',
                             [(mode,f,k) for f,k in added.items()])
    live = set(conn.exec_driver_sql('SELECT DISTINCT cluster FROM face_members WHERE mode=?',(mode,)).scalars())
    targets = defaultdict(Counter)
    for _,a,b in moves:
        if a not in live:
            targets[a][b]+=1
    redirects = {a:c.most_common(1)[0][0] for a,c in targets.items()}
    for a,b in previous.get('redirects',{}).items():
        redirects.setdefault(a,redirects.get(b,b))
    key = 'album-v2:'+mode+':'+new_id()
    save(conn,key,dict(**plan,previous=previous,after=signature(conn,mode)))
    save(conn,'album-grouping:'+mode,dict(version=key,redirects=redirects,pairs=plan['pairs']))



def rollback(db,mode):
    with _manual_grouping_transaction(db) as conn:
        state = head(conn,mode)
        run = read(conn,state['version']) if state else None
        if not run or run['mode']!=mode or signature(conn,mode)!=run['after']:
            raise ValueError('no matching version')
        if run.get('added'):
            frozen = album_policy.protected(conn,mode)
            if set(run['added'].values()) & frozen:
                raise ValueError('manual group protected')
            conn.exec_driver_sql('DELETE FROM face_members WHERE mode=? AND face=? AND NOT pinned AND NOT excluded',
                                 [(mode,f) for f in run['added']])
        if run['moves']:
            change(conn,mode,[(f,b,a) for f,a,b in run['moves']])
        if run.get('component'):
            conn.exec_driver_sql('DELETE FROM runtime_state WHERE component=?',(run['component'],))
        if run['created']:
            conn.exec_driver_sql('DELETE FROM face_clusters WHERE mode=? AND id=?',
                                 [(mode,k) for k in run['created']])
        if signature(conn,mode)!=run['before']:
            raise ValueError('rollback mismatch')
        save(conn,'album-grouping:'+mode,run['previous'])


def execute(db,mode,apply=False,undo=False):
    if apply and undo:
        raise ValueError('choose apply or rollback')
    plan = None if undo else preview(db,mode)
    result = {} if undo else plan['report']
    if undo or (apply and plan['moves']):
        backup = backup_database(db.path)
        if not backup:
            raise ValueError('backup failed')
        if undo:
            rollback(db,mode)
        else:
            publish(db,plan)
        return dict(result,backup=str(backup))
    return result
