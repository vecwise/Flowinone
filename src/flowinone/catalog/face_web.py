"""Browse persistent face groups without changing directory credits."""
import json
from urllib.parse import urlencode

from flask import abort, redirect, render_template, request, url_for

from src.flowinone.web.browse_modes import current_mode
from . import face_jobs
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
    db, mode = _database(), current_mode()
    if 'eagle' not in _sources():
        abort(404)
    visible, edges = browse_scope(db, mode, ('eagle',))
    with db.write_transaction() as conn:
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
        try:
            key = edit(conn, mode, data[key], request.form.get('action'), set(request.form.getlist('face')),
                       label, target, data.get(request.form.get('other')))
        except ValueError as exc:
            abort(400, description=str(exc))
    return redirect(_url('faces', key=key, tab=request.args.get('tab'),
                         page=request.args.get('page', type=int)), 303)


def _source(mode, item, seconds, back):
    if seconds is not None:
        return url_for('catalog.video_watch', item_id=item, mode=mode,
                       source='eagle', t=seconds, return_to=back)
    return image_reader_url(item, 'eagle', mode, back)


def _works(db, mode, group, visible, ids):
    back = _url('faces',key=group['id'])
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
    group = data.get(key)
    if key and not group:
        abort(404)
    term = request.args.get('q','').strip()[:100]
    state = request.args.get('state','')
    order = request.args.get('order','count')
    tab = request.args.get('tab','')
    images = set()
    if group:
        images.add(group['cover'])
        if tab in ('manage','excluded'):
            cards, page, pages = _page(group['faces' if tab=='manage' else 'excluded'])
            images.update(r.id for r in cards)
            back = _url('faces', key=key, tab=tab, page=page)
            cards = [dict(id=r.id, url=_source(mode, r.item_id, r.seconds, back),
                          source=_timecode(r.seconds) if r.seconds is not None else '查看原圖') for r in cards]
        else:
            items = [i for i in group['works'] if tab not in MEDIA or visible[i]['item_type']==tab]
            items.sort(key=lambda i: (visible[i]['added_at'] or '',i), reverse=True)
            ids, page, pages = _page(items)
            cards = list(_works(db,mode,group,visible,ids))
            images.update(r['face'] for r in cards if not r['image'])
        total = group['count']
    else:
        results = [g for g in data.values() if (g['excluded'] if state=='excluded' else g['faces'])
                   and (state not in ('confirmed','unknown') or g['confirmed']==(state=='confirmed'))
                   and (tab not in MEDIA or g['counts'][tab])
                   and term.casefold() in (g['name']+' '+(g['person'] or '')).casefold()]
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
        cards=cards,total=total,page=page,pages=pages,pictures=pictures,term=term,state=state,tab=tab,
        order=order,people=people,others=data.values(),available=available,auto=auto,status=status,
        missing_numpy=missing_numpy)
