"""Reconcile affected automatic album components after a complete scan."""
import json

from .album_guards import Guards
from . import album_local, album_rollout
from .browse import CatalogService
from .face_jobs import enabled
from .face_tuning import read_sample
from .home_scope import browse_scope


def vectors(conn,d,ids):
    import numpy as np
    rows = conn.exec_driver_sql("""SELECT id,embedding FROM face_observations
        WHERE id IN (SELECT value FROM json_each(?))""",(json.dumps(sorted(ids)),))
    for f,blob in rows:
        v = np.frombuffer(blob,'<f4')
        if not np.isfinite(v).all() or abs(float(v@v)-1)>.01:
            raise ValueError('人臉向量未正規化')
        d.vectors[f] = v
    if ids-d.vectors.keys():
        raise RuntimeError('人臉資料已變更，請重試')


def update(db,mode,library):
    revision = CatalogService(db).catalog_revision()
    visible,edges = browse_scope(db,mode,('eagle',))
    component = 'album-cache:'+mode+':'+library
    with db.engine.connect() as conn:
        if enabled(conn).get(mode)!=library:
            return {}
        state = album_rollout.read(conn,component)
        guards = Guards.read(conn,mode)
        before = album_rollout.signature(conn,mode)
        d = read_sample(conn,mode,visible,edges,vectors=False,pending=True)
        proposal = album_local.plan(d,guards,state,lambda ids:vectors(conn,d,ids))
        if proposal.state is state:
            return dict(changed=0,assigned=0,moved=0)
    removed = len(state.get('albums',{}).keys()-d.albums.keys())
    changed = proposal.state['changed']-removed
    stats = dict(changed=changed,removed=removed,reused=len(d.albums)-changed,
                 assigned=len(proposal.added),moved=len(proposal.moves),
                 affected=len(proposal.affected),review=len(proposal.state['uncertain']))
    proposal.state['stats'] = stats
    with db.write_transaction() as conn:
        conn.exec_driver_sql('BEGIN IMMEDIATE')
        if enabled(conn).get(mode)!=library:
            return {}
        if (CatalogService(db).catalog_revision()!=revision or Guards.read(conn,mode)!=guards
                or before!=album_rollout.signature(conn,mode)):
            raise RuntimeError('分群或人工資料已更新，請重試')
        album_rollout.install(conn,dict(mode=mode,component=component,cache=proposal.state,
            before=before,moves=proposal.moves,added=proposal.added,report=stats,
            created=sorted(set(proposal.result.values())-set(d.old.values())),pairs=proposal.state['pairs']))
        CatalogService.mark_browse_data_changed(db,connection=conn)
    return stats
