"""Recompute visible conflicts on submission. Never infer a work credit from a face."""
from collections import defaultdict
from hashlib import sha256
import json

from flask import abort, redirect, render_template, request

from src.flowinone.web.browse_modes import current_mode
from .browse import CatalogService
from .directory_web import _sources, _url
from .face_clusters import groups, observations
from .face_identity import clues
from .face_matching import face_images
from .face_review import membership
from .face_rules import record
from .face_web import _people, _page, _source
from .home_scope import browse_scope
from .http import bp, _database
from .person_registry import register
from .user_state import user_state_transaction


def conflicts(conn, mode, visible, edges):
    people = _people(conn,mode,visible)
    faces = [r for r in observations(conn,mode,visible) if r.cluster and not r.excluded]
    data = groups(faces,visible,edges,people)
    clues(conn,mode,visible,data.values(),people)
    pinned = defaultdict(dict)
    for face,target in conn.exec_driver_sql('SELECT face_id,target FROM person_face_references'):
        if target in people:
            pinned[face][target] = people[target]
    portraits = {}
    for f in faces:
        for key in pinned.get(f.id,()):
            portraits.setdefault(key,f.id)
    pending = defaultdict(list)
    for r in conn.exec_driver_sql('SELECT * FROM face_disputes WHERE mode=?',(mode,)):
        if r.target in people:
            pending[r.cluster].append(r)
    resolved = {token:action for token,action in conn.exec_driver_sql("""SELECT
        json_extract(details,'$.token'),action FROM face_decision_log WHERE mode=?
        AND action IN ('keep','coexist','resolve','reopen') ORDER BY id""",(mode,))}
    results = []
    for key,g in data.items():
        refs = {k for f in g['faces'] for k in pinned.get(f.id,())}
        current = g['target'] if g['person'] else ''
        signed = {h['key'] for h in g['clues'] if h['signed']}
        tags = {h['key'] for h in g['clues'] if h['tags']}
        known = refs | ({current} if current else set())
        samples = {f.id:f for f in g['faces']}
        proposals = [r for r in pending[key] if not r.face or r.face in samples]
        options = known | signed | tags | {r.target for r in proposals}
        if proposals or len(known)>1:
            kind = 'manual'
        elif known and (signed-known or tags-known):
            kind = 'credit'
        elif len(signed)>1 or (signed and tags-signed):
            kind = 'mixed'
        else:
            continue
        sample_ids = list(dict.fromkeys([g['cover'],*[r.face for r in proposals if r.face],
                       *(f.id for f in g['faces'] if pinned.get(f.id)),
                       *(h['samples'][0].id for h in g['clues'] if h['samples'])]))
        fingerprint = [key,mode,membership(g),current,sorted(options),sorted(signed),sorted(tags),
                       sorted((i,k) for i in samples for k in pinned.get(i,())),
                       sorted((r.face,r.target,r.reason,r.created_at) for r in proposals),
                       sorted((h['key'],h['signed'],h['tags']) for h in g['clues'])]
        # A deliberate change can leave a valid multi-credit discrepancy.
        # Acknowledge that exact post-change state, not future new evidence.
        def signature(target,proposed):
            state = list(fingerprint)
            state[3] = target
            state[4] = sorted(refs | signed | tags | ({target} if target else set()) |
                              {r.target for r in proposed})
            if not proposed:
                state[8] = []
            return sha256(json.dumps(state).encode()).hexdigest()
        token = signature(current,proposals)
        result = resolved.get(token)
        results.append(dict(token=token,group=g,kind=kind,refs=refs,current=current,
            portraits={k:portraits[k] for k in options if k in portraits},
            after={k:signature(k,[]) for k in options},
            signed=signed,tags=tags,options=sorted(options,key=lambda k:(people[k],k)),
            reasons=[(r.reason,r.target) for r in proposals], samples=[samples[i] for i in sample_ids[:6]],
            done=result if result!='reopen' else None))
    results.sort(key=lambda r: (r['kind']!='manual',-r['group']['count'],r['token']))
    return results,people


def decide(conn,mode,row,people,action,target):
    group = row['group']
    cluster = group['id']
    if row['done']:
        if action!='reopen':
            abort(409)
    elif action=='resolve':
        if target not in row['options'] or row['refs']-{target}:
            abort(409,description='其他人物仍有指定參考臉，請先拆群或移除該參考。')
        # Also protect references outside the visible subset.
        if conn.exec_driver_sql("""SELECT 1 FROM face_members m JOIN person_face_references r
                ON m.face=r.face_id WHERE m.mode=? AND m.cluster=? AND r.target LIKE ?
                AND r.target!=? LIMIT 1""",(mode,cluster,f'dir-people-{mode}-%',target)).first():
            abort(409,description='群內仍有其他人物的參考臉。')
        register(conn,mode,target,people[target])
        conn.exec_driver_sql("UPDATE face_clusters SET target=?,label='' WHERE mode=? AND id=?",
                             (target,mode,cluster))
        conn.exec_driver_sql("UPDATE face_members SET pinned=1 WHERE mode=? AND cluster=?",(mode,cluster))
        conn.exec_driver_sql("DELETE FROM face_identity_decisions WHERE mode=? AND cluster=? AND target=?",
                             (mode,cluster,target))
        conn.exec_driver_sql("DELETE FROM face_disputes WHERE mode=? AND cluster=?",(mode,cluster))
    elif action not in ('keep','coexist') or (action=='coexist' and row['kind']=='manual'):
        abort(400)
    record(conn,mode,action,cluster=cluster,token=row['token'],target=target,
           previous=group['target'],previous_label=group['label'],options=row['options'])
    if action=='resolve' and row['after'][target]!=row['token']:
        record(conn,mode,'resolve',cluster=cluster,target=target,token=row['after'][target])


@bp.route('/faces/conflicts/',methods=['GET','POST'])
def face_conflicts():
    if 'eagle' not in _sources():
        abort(404)
    db,mode = _database(),current_mode()
    revision = CatalogService(db).catalog_revision()
    visible,edges = browse_scope(db,mode,('eagle',))
    with db.engine.connect() as conn:
        rows,people = conflicts(conn,mode,visible,edges)
        from .face_tuning import read_sample, audit
        sample = read_sample(conn,mode,visible,edges,vectors=False)
        mixed = audit(sample,sample.old)
        from .album_rollout import head
        from .album_rollout import read
        library = conn.exec_driver_sql("SELECT source_signature FROM catalog_sync_state WHERE source_kind='eagle'").scalar()
        cache = read(conn,'album-cache:'+mode+':'+str(library))
        pairs = cache.get('pairs',head(conn,mode).get('pairs',[]))
        for row in rows:
            row['audit'] = mixed.get(row['group']['id'])
    if request.method=='POST':
        row = next((r for r in rows if r['token']==request.form.get('token')),None)
        if not row:
            abort(409,description='群組或證據已更新，請重新整理。')
        with user_state_transaction(db) as conn:
            conn.exec_driver_sql('BEGIN IMMEDIATE')
            if CatalogService(db).catalog_revision()!=revision:
                abort(409)
            decide(conn,mode,row,people,request.form.get('action'),request.form.get('target',''))
        return redirect(_url('face_conflicts'),303)
    tabs = dict(all='待處理',albums='跨署名主群',similar='跨署名相似相簿',fragmented='同署名異群',uncertain='增量待核對',secondary='相簿次群',manual='人工判定',credit='署名或標籤',mixed='多個姓名',done='已核對')
    tab = request.args.get('tab','all')
    if tab not in tabs:
        abort(404)
    sections = {k:[r for r in rows if (r['done'] if k=='done' else
                not r['done'] and k in ('all',r['kind']))] for k in tabs}
    sections['albums'] = sorted([r for r in rows if r['audit'] and not r['done']],
                                key=lambda r:-r['audit']['pairs'])
    sections['similar'] = [pair for pair in pairs if all(
        len(sample.credits.get(a,()))==1 and any(sample.faces.get(p)==f for p in sample.albums.get(a,()))
        for a,f in pair) and sample.credits[pair[0][0]]!=sample.credits[pair[1][0]]]
    for section in ('uncertain','secondary'):
        sections[section] = [pair for pair in cache.get(section,[]) if all(
            any(sample.faces.get(p)==f for p in sample.albums.get(a,())) for a,f in pair)
            and sample.old[pair[0][1]]!=sample.old[pair[1][1]]]
    from .face_tuning import fragmented
    sections['fragmented'] = fragmented(sample)
    cards,page,pages = _page(sections[tab])
    similar = []
    if tab in ('similar','fragmented','uncertain','secondary'):
        for pair in cards:
            similar.append([(sample.old[f], f, people.get('dir-people-'+mode+'-'+next(iter(sample.credits.get(a,())),''),'未署名'))
                            for a,f in pair])
        cards = []
    ids = {f.id for r in cards for f in r['samples']}
    ids.update(f for pair in similar for _,f,_ in pair)
    ids.update(i for r in cards for i in r['portraits'].values())
    with db.engine.connect() as conn:
        images = face_images(conn,ids,visible)
    back = _url('face_conflicts',tab=tab,page=page)
    links = {f.id:_source(mode,f.item_id,f.seconds,back) for r in cards for f in r['samples']}
    links.update({f:_source(mode,p,None,back) for p,f in sample.faces.items() if f in ids})
    return render_template('face_conflicts.html',similar=similar,title='身分衝突',link=_url,people=people,
        cards=cards,page=page,pages=pages,sections=sections,tabs=tabs,tab=tab,images=images,links=links)
