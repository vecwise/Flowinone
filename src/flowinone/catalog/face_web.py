"""Browse persistent face groups without changing directory credits."""
import json
from urllib.parse import urlencode

from flask import abort, redirect, render_template, request, url_for

from src.flowinone.web.browse_modes import current_mode
from . import face_jobs, face_review
from .face_identity import clues
from .person_registry import register
from .face_rules import Dispute, record
from .user_state import user_state_transaction
from src.flowinone.identifiers import utc_now_text
from .aliases import AliasMap
from .albums import album_page_path
from .directories import _links
from .directory_web import _sources, _url
from .face_clusters import edit, grouped, groups, observations
from .face_matching import face_images
from .home_discovery import HomeDiscoveryService
from .home_scope import browse_scope
from .http import _database, bp
from .presentation import image_reader_url
from .video_face_candidates import _timecode

MEDIA = {'video':'影片', 'image':'圖片', 'album':'圖集'}


@bp.app_template_global()
def work_faces(item):
    db, mode = _database(), current_mode()
    with db.engine.connect() as conn:
        ids = {r[0] for r in conn.exec_driver_sql("""
            SELECT DISTINCT m.cluster FROM face_observations f JOIN face_members m ON m.face=f.id
            WHERE m.mode=? AND NOT m.excluded AND f.item_id IN
            (SELECT ? UNION SELECT member_id FROM catalog_album_members WHERE album_id=?)""",
            (mode, item, item))}
        if not ids:
            return []
        visible, edges = browse_scope(db, mode, ('eagle',))
        if item not in visible:
            return []
        rows = observations(conn, mode, visible, ids)
        data = groups(rows, visible, edges, _people(conn, mode, visible))
        matches = [g for g in data.values() if item in g['works'] or
                   any(r.item_id == item for r in g['faces'])]
        matches.sort(key=lambda g: -len(g['works'].get(item, ())))
        images = face_images(conn, [g['cover'] for g in matches[:6]], visible)
        for g in matches[:6]:
            g['portrait'] = images.get(g['cover'])
            g['timestamps'] = [(t, _timecode(t)) for t in sorted({
                r.seconds for r in g['faces'] if r.item_id == item and r.seconds is not None})]
        return matches


def _filters():
    args = request.args
    minimum = args.get('minimum', 2, type=int)
    return dict(q=args.get('q', '').strip()[:100], state=args.get('state', ''),
                order=args.get('order', 'count'), media=args.get('media', ''),
                minimum=minimum if minimum in (1, 2, 5) else 2, review=args.get('review', ''))


def _matches(group, filters):
    state, media = filters['state'], filters['media']
    if state == 'excluded':
        if not group['excluded']:
            return False
    elif group['count'] < filters['minimum']:
        return False
    if state == 'clues' and not group['clues']:
        return False
    if state == 'unlinked' and group['person']:
        return False
    if state in ('confirmed', 'unknown') and group['confirmed'] != (state == 'confirmed'):
        return False
    counts = group['counts']
    if media in MEDIA and not counts[media]:
        return False
    if media == 'mixed' and not (counts['video'] and (counts['image'] or counts['album'])):
        return False
    if media == 'albums' and counts['album'] < 2:
        return False
    review = filters['review']
    if review in ('pending', 'reviewed') and not group[review]:
        return False
    return filters['q'].casefold() in ' '.join([group['name'], group['person'] or '',
                                           *(h['name'] for h in group['clues'])]).casefold()


def _page(rows):
    pages = max(1, (len(rows)+47)//48)
    page = min(pages, max(1, request.args.get('page', 1, type=int)))
    return rows[(page-1)*48:page*48], page, pages


def _people(conn, mode, visible):
    return {f'dir-people-{mode}-{ref}': name for ref,name,item in
            _links(conn, 'people', mode, AliasMap(conn)) if item in visible}


@bp.post('/faces/auto/')
def faces_auto():
    db, mode = _database(), current_mode()
    if 'eagle' not in _sources():
        abort(404)
    enable = request.form.get('enable') == '1'
    with db.write_transaction() as conn:
        library = conn.exec_driver_sql("SELECT source_signature FROM catalog_sync_state WHERE source_kind='eagle'").scalar()
        if not library:
            abort(409)
        if enable:
            conn.exec_driver_sql('INSERT OR IGNORE INTO face_auto_index VALUES(?,?)', (library,mode))
        else:
            conn.exec_driver_sql('DELETE FROM face_auto_index WHERE library=? AND mode=?', (library,mode))
    if enable:
        face_jobs.enqueue(db, mode)
    return redirect(_url('faces'), 303)


@bp.post('/faces/<key>/')
def faces_edit(key):
    try:
        return _edit(key)
    except Dispute as exc:
        return disputed(exc)


def disputed(exc):
    exc.save(_database())
    return render_template('face_dispute.html',reason=str(exc),link=_url),409


def _edit(key):
    db, mode = _database(), current_mode()
    if 'eagle' not in _sources():
        abort(404)
    visible, edges = browse_scope(db, mode, ('eagle',))
    with user_state_transaction(db) as conn:
        conn.exec_driver_sql('BEGIN IMMEDIATE')
        people = _people(conn, mode, visible)
        rows = observations(conn, mode, visible)
        data = groups([r for r in rows if r.cluster], visible, edges, people)
        if key not in data:
            abort(404)
        label = request.form.get('label','').strip()
        target = request.form.get('target','')
        if len(label)>80 or (target and target not in people):
            abort(400)
        action = request.form.get('action')
        if action == 'identity' and target:
            register(conn,mode,target,people[target])
        if action in ('lock','unlock'):
            record(conn,mode,action,cluster=key)
        elif action in ('pending', 'reviewed'):
            try:
                face_review.decide(conn, mode, data[key], request.form.get('signature'), action)
                record(conn,mode,action,cluster=key,signature=request.form.get('signature'))
            except ValueError as exc:
                abort(409, description=str(exc))
        else:
            try:
                key = edit(conn, mode, data[key], action, set(request.form.getlist('face')),
                           label, target, data.get(request.form.get('other')))
            except Dispute:
                raise
            except ValueError as exc:
                abort(400, description=str(exc))
    return redirect(_url('faces', key=key, tab=request.args.get('tab'),
                         page=request.args.get('page', type=int), origin=request.args.get('origin', type=int),
                         **_filters()), 303)


def _source(mode, item, seconds, back):
    if seconds is not None:
        return url_for('catalog.video_watch', item_id=item, mode=mode,
                       source='eagle', t=seconds, return_to=back)
    return image_reader_url(item, 'eagle', mode, back)


def _works(db, mode, group, visible, ids, back):
    covers = HomeDiscoveryService(db).covers([dict(key=i, sample_ids=[i]) for i in ids], ('eagle',))
    with db.engine.connect() as conn:
        titles = dict(conn.exec_driver_sql("""SELECT id,title FROM catalog_items
            WHERE id IN (SELECT value FROM json_each(?))""", (json.dumps(ids),)).all())
    for item in ids:
        kind = visible[item]['item_type']
        rows = group['works'][item]
        links = []
        primary = None
        if kind == 'video':
            for t in sorted({r.seconds or 0 for r in rows}):
                links.append((_timecode(t), _source(mode, item, t, back)))
        else:
            for n, photo in enumerate(dict.fromkeys(r.item_id for r in rows), 1):
                links.append((f'照片 {n}', _source(mode, photo, None, back)))
            if kind == 'album':
                album = album_page_path(item) + '?' + urlencode(dict(mode=mode, source='eagle', sort='page_order', return_to=back))
                primary = album + '&' + urlencode({'resume_page': rows[0].item_id})
                links.append(('整本圖集', album))
        yield dict(title=titles[item], kind=kind, url=primary or links[0][1], links=links if kind!='image' else [],
                   image=next((v['url'] for v in covers.get(item, ())), ''), face=rows[0].id)


@bp.get('/faces/')
@bp.get('/faces/<key>/')
def faces(key=None):
    db, mode = _database(), current_mode()
    available = 'eagle' in _sources()
    visible, edges = browse_scope(db, mode, ('eagle',)) if available else ({}, ())
    missing_numpy = False
    try:
        rows = grouped(db, mode, visible) if visible else []
    except ModuleNotFoundError as exc:
        if exc.name != 'numpy':
            raise
        missing_numpy = True
        with db.engine.connect() as conn:
            rows = [r for r in observations(conn, mode, visible) if r.cluster]
    with db.engine.connect() as conn:
        people = _people(conn, mode, visible) if rows else {}
        auto = available and mode in face_jobs.enabled(conn)
        status = conn.exec_driver_sql("""SELECT status FROM processing_jobs WHERE job_type='catalog_face_index'
            AND json_extract(payload_json,'$.mode')=? AND json_extract(payload_json,'$.library')=
            (SELECT source_signature FROM catalog_sync_state WHERE source_kind='eagle')
            ORDER BY status IN ('pending','running','retry') DESC, updated_at DESC LIMIT 1""",
            (mode,)).scalar() if auto else None
    data = groups(rows, visible, edges, people)
    work = request.args.get('work') if not key else None
    if work:
        if work not in visible:
            abort(404)
        data = {k:g for k,g in data.items() if work in g['works'] or
                any(r.item_id == work for r in g['faces'])}
    group = data.get(key)
    if key and not group:
        from .album_rollout import head
        with db.engine.connect() as conn:
            dest = head(conn,mode).get('redirects',{}).get(key)
        if dest in data:
            return redirect(_url('faces',key=dest))
        abort(404)
    filters = _filters()
    if work:
        filters['work'] = work
    state, order = filters['state'], filters['order']
    tab = request.args.get('tab','')
    if not key and tab in MEDIA:
        filters['media'] = tab
    origin = request.args.get('origin', 1, type=int)
    candidates = [group] if group else list(data.values())
    with db.engine.connect() as conn:
        if group:
            from .album_policy import locks
            group['locked'] = key in locks(conn,mode)
        if candidates:
            clues(conn, mode, visible, candidates, people)
        missing_numpy |= face_review.annotate(conn, mode, candidates, detailed=tab=='review' and bool(group))
    images = set()
    if group:
        images.add(group['cover'])
        if tab in ('manage','excluded','review'):
            choices = group['excluded' if tab=='excluded' else 'faces']
            if tab == 'review':
                choices = sorted(choices, key=lambda r: -group['disagreements'].get(r.id, 0))
            cards, page, pages = _page(choices)
            images.update(r.id for r in cards)
            back = _url('faces', key=key, tab=tab, page=page, origin=origin, **filters)
            cards = [dict(id=r.id, low=group['disagreements'].get(r.id),
                          url=_source(mode, r.item_id, r.seconds, back),
                          source=_timecode(r.seconds) if r.seconds is not None else '查看原圖') for r in cards]
        else:
            items = [i for i in group['works'] if tab not in MEDIA or visible[i]['item_type']==tab]
            items.sort(key=lambda i: (visible[i]['added_at'] or '',i), reverse=True)
            ids, page, pages = _page(items)
            back = _url('faces', key=key, tab=tab, page=page, origin=origin, **filters)
            cards = list(_works(db, mode, group, visible, ids, back))
            images.update(r['face'] for r in cards if not r['image'])
        total = group['count']
    else:
        results = [g for g in data.values() if _matches(g, filters)]
        results.sort(key=lambda g: g['name'].casefold())
        if order in ('recent','count'):
            results.sort(key=lambda g:g[order],reverse=True)
        total = len(results)
        cards, page, pages = _page(results)
        images.update(g['cover'] or g['excluded'][0].id for g in cards)
    images.discard(None)
    with db.engine.connect() as conn:
        pictures = face_images(conn, images, visible)
    return render_template('faces.html',title='人臉探索 · Flowinone',link=_url,media=MEDIA,group=group,
        cards=cards,total=total,page=page,pages=pages,pictures=pictures,term=filters['q'],state=state,tab=tab,
        filters=filters,origin=origin,pending=sum(bool(g.get('pending')) for g in candidates),
        order=order,people=people,others=data.values(),available=available,auto=auto,status=status,
        missing_numpy=missing_numpy)


@bp.route('/directory/<key>/identities/', methods=['GET','POST'])
def identities(key):
    from collections import Counter
    from .browse import CatalogService
    from .directory_web import _row
    from .face_identity import identity_queue
    from .face_matching import set_reference

    db, mode = _database(), current_mode()
    revision = CatalogService(db).catalog_revision()
    row = _row(key, refresh=request.method=='POST')
    if row['kind'] != 'people' or 'eagle' not in _sources():
        abort(404)
    visible, _ = browse_scope(db, mode, ('eagle',))
    choices = identity_queue(db,mode,{key})[key]
    statuses = dict(pending='待確認',linked='已關聯',later='稍後確認',rejected='已排除')
    status = request.args.get('status','pending')
    if status not in statuses:
        abort(400)
    if request.method == 'POST':
        choice = next((r for r in choices if r['id']==request.form.get('cluster')
                       and r['signature']==request.form.get('signature') and r['status']==status), None)
        if not choice:
            abort(409)
        action = request.form.get('action')
        if action == 'confirm':
            face = request.form.get('face')
            if face not in choice['samples']:
                abort(400)
            try:
                set_reference(db,row,face,False,True,revision,cluster=choice['id'])
            except Dispute as exc:
                return disputed(exc)
            except ValueError as exc:
                abort(409, description=str(exc))
            status = 'linked'
        elif action in ('rejected','later','pending') and status != 'linked':
            with user_state_transaction(db) as conn:
                conn.exec_driver_sql('BEGIN IMMEDIATE')
                if CatalogService(db).catalog_revision()!=revision:
                    abort(409)
                args = (mode,choice['id'],key)
                record(conn,mode,action,cluster=choice['id'],target=key)
                if action=='pending':
                    conn.exec_driver_sql('DELETE FROM face_identity_decisions WHERE mode=? AND cluster=? AND target=?',args)
                else:
                    conn.exec_driver_sql('INSERT OR REPLACE INTO face_identity_decisions VALUES(?,?,?,?,?,?)',
                                         (*args,choice['signature'],action,utc_now_text()))
        else:
            abort(400)
        return redirect(_url('identities',key=key,status=status),303)
    cards,page,pages = _page([r for r in choices if r['status']==status])
    ids = {i for r in cards for i in r['samples'] or [r['cover']]}
    with db.engine.connect() as conn:
        pictures = face_images(conn,ids,visible)
    return render_template('identities.html',title='確認人物 · '+row['label'],row=row,link=_url,
        status=status,statuses=statuses,counts=Counter(r['status'] for r in choices),cards=cards,
        pictures=pictures,page=page,pages=pages)
