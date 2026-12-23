"""Browse directories and manage intentionally selected works."""
from flask import abort, redirect, render_template, request, url_for
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from src.flowinone.identifiers import new_id, utc_now_text
from src.flowinone.web.browse_modes import current_mode
from src.flowinone.web.browse_sources import current_sources, explicit_sources
from .browse import CatalogService
from .collections import get_collection
from .directories import KINDS, decorate, directory, resolve
from .home_discovery import HomeDiscoveryService
from .http import _database, bp
from .media import MEDIA_LABELS
from .presentation import image_reader_url, visible_items
from .person_portraits import choices, choose, forget_choice
from .query import CatalogQuery
from .smart_collections import SmartCollectionService
from .user_state import user_state_transaction


def _sources():
    from .blueprint import is_eagle_available
    return tuple(s for s in current_sources() if s != 'eagle' or
                 (is_eagle_available() and CatalogService(_database())._eagle_allowed()))


def _url(endpoint, **values):
    return url_for('catalog.' + endpoint, mode=current_mode(), source=explicit_sources(), **values)


def _row(key, *, refresh=False):
    try:
        row = resolve(_database(), key, _sources(), refresh=refresh)
    except LookupError:
        abort(404)
    if row['mode'] != current_mode():
        abort(404)
    return row


def open_directory_entry(collection):
    from .blueprint import _navigator_results, _navigator_query
    row = _row(collection.key)
    manual = row['kind'] == 'manual'
    sort = 'manual_order' if manual else 'series_order' if row['ref'].startswith('series-') else 'recently_added'
    query = CatalogQuery.create(mode=row['mode'], sources=current_sources(), target='collection:' + row['key'],
                                sort=sort, presentation='' if manual else 'works')
    if request.args.get('target') == query.target:
        query = _navigator_query()
    return _navigator_results(CatalogService(_database()), query)


def detail(query, sources):
    row = _row(query.target.partition(':')[2])
    return decorate(_database(), [row], sources)[0]


def favorite_key(key, mode):
    if key.startswith('series-'):
        return f'dir-series-{mode}-{key}'
    if key.startswith('topic-'):
        return f'dir-topics-{mode}-{key}'
    return key


def favorite_state(query, collection):
    key = favorite_key(query.target.partition(':')[2], query.mode)
    with _database().engine.connect() as conn:
        saved = conn.execute(text('SELECT favorite FROM directory_preferences WHERE target=:key'),
                             {'key': key}).scalar()
    return dict(key=key, label=collection['label'], favorite=bool(saved))


def _cards(db, mode, sources, kind, favorites):
    if kind not in ('smart', 'favorites'):
        yield from directory(db, kind, mode, sources).values()
        return
    home = HomeDiscoveryService(db)
    if kind == 'smart':
        entries = SmartCollectionService(db).list()
    else:
        entries = []
        for key in sorted(favorites):
            try:
                if key.startswith('dir-'):
                    if key.split('-', 3)[2] == mode:
                        yield resolve(db, key, sources)
                else:
                    entries.append(get_collection(key, db))
            except LookupError:
                # An automatic subject may disappear after a source refresh.
                continue
    for entry in entries:
        if entry.mode == mode:
            stats = home.statistics(entry, sources) if sources else dict(count=0, sample_ids=[], updated_at='')
            yield dict(**stats, label=entry.label, kind='smart', key=entry.key, recent=stats['updated_at'])


@bp.get('/directory/<kind>/')
def directory_page(kind):
    if kind not in KINDS:
        abort(404)
    db, mode, sources = _database(), current_mode(), _sources()
    term = request.args.get('q', '').strip()[:300]
    order = request.args.get('order', 'count')
    with db.engine.connect() as conn:
        favorites = set(conn.execute(text('SELECT target FROM directory_preferences WHERE favorite=1')).scalars())
    rows = [r for r in _cards(db, mode, sources, kind, favorites)
            if any(term.casefold() in label.casefold() for label in (r['label'], *r.get('aliases', [])))
            and (not request.args.get('favorite') or r['key'] in favorites)]
    if kind == 'people' and request.args.get('missing'):
        rows = [r for r in rows if not r.get('reference_source')]
    if kind == 'people' and request.args.get('recurring'):
        from .face_identity import identity_queue
        queue = identity_queue(db,mode,{r['key'] for r in rows}) if rows and 'eagle' in sources else {}
        rows = [r for r in rows if any(c['status']=='pending' and c['signed']>=2
                                      for c in queue.get(r['key'],()))]
    rows.sort(key=lambda r: (r['label'].casefold(), r['key']))
    if order in ('count', 'recent'):
        rows.sort(key=lambda r: r[order], reverse=True)
    pages = max(1, (len(rows) + 47) // 48)
    page = min(pages, max(1, request.args.get('page', 1, type=int)))
    return render_template('directory.html', kinds=KINDS, kind=kind, title=KINDS[kind] + ' · Flowinone',
                           cards=decorate(db, rows[(page-1)*48:page*48], sources), page=page, pages=pages,
                           total=len(rows), term=term, order=order, link=_url)


def _info():
    label = request.form.get('label', '').strip()
    description = request.form.get('description', '').strip()
    if not label or len(label) > 80 or len(description) > 400:
        abort(400, description='請填寫 1 至 80 字的名稱，說明最多 400 字。')
    return dict(label=label, description=description)


@bp.post('/directory/manual/new/')
def manual_new():
    ref = new_id()
    try:
        with user_state_transaction(_database()) as conn:
            conn.execute(text('INSERT INTO manual_collections VALUES(:id,:mode,:label,:description,:now)'),
                         dict(id=ref, mode=current_mode(), now=utc_now_text(), **_info()))
    except IntegrityError:
        abort(409, description='這個模式已有同名手動集合。')
    return redirect(_url('directory_edit', key=f'dir-manual-{current_mode()}-{ref}', pick=1), 303)


@bp.post('/directory/<key>/favorite/')
def directory_favorite(key):
    if not key.startswith('dir-'):
        try:
            if get_collection(key, _database()).mode != current_mode():
                abort(404)
        except LookupError:
            abort(404)
        kind = 'smart'
    else:
        kind = _row(key)['kind']
    if request.form.get('directory') == 'favorites':
        kind = 'favorites'
    with _database().write_transaction() as conn:
        conn.execute(text("""INSERT INTO directory_preferences(target,favorite) VALUES(:key,1)
            ON CONFLICT(target) DO UPDATE SET favorite=1-favorite"""), {'key': key})
    if request.form.get('detail'):
        original = request.form.get('original', '')
        if original and favorite_key(original, current_mode()) == key:
            key = original
        return redirect(_url('collection_entry', collection_key=key), 303)
    return redirect(_url('directory_page', kind=kind, **{k: request.args[k] for k in
                    ('q', 'order', 'favorite', 'page') if k in request.args}), 303)


def _change(row, sources):
    db, action, item = _database(), request.form.get('action'), request.form.get('item')
    data = dict(key=row['key'], ref=row['ref'], item=item)
    manual = row['kind'] == 'manual'
    if action == 'face' and row['kind'] == 'people':
        with user_state_transaction(db) as conn:
            try:
                choose(conn, row, request.form.get('token'),
                       use_for_matching=request.form.get('match_cover') == '1')
            except LookupError as exc:
                abort(409, description=str(exc))
        return redirect(_url('collection_entry', collection_key=row['key']), 303)
    if action not in ('cover', 'reset') and not manual:
        abort(400)
    if action == 'add':
        if not sources or not item or not CatalogService(db).matching_ids(
                CatalogQuery.create(mode=current_mode(), sources=sources), [item]):
            abort(400)
    elif action not in ('reset', 'edit', 'delete') and item not in row['members']:
        abort(400)
    transaction = (db.write_transaction() if action in ('cover', 'reset') and row['kind'] != 'people'
                   else user_state_transaction(db))
    with transaction as conn:
        if action in ('cover', 'reset'):
            if row['kind'] == 'people':
                forget_choice(conn, row['key'])
            for k, default, low, high in [('x', 50, 0, 100), ('y', 50, 0, 100), ('zoom', 1, 1, 8)]:
                data[k] = request.form.get(k, default, type=float)
                if not low <= data[k] <= high:
                    abort(400)
            if action == 'reset':
                data['item'] = None
            conn.execute(text("""INSERT INTO directory_preferences(target,cover_id,x,y,zoom)
                VALUES(:key,:item,:x,:y,:zoom) ON CONFLICT(target) DO UPDATE SET
                cover_id=:item,x=:x,y=:y,zoom=:zoom"""), data)
        elif action == 'add':
            conn.execute(text("""INSERT OR IGNORE INTO manual_collection_items
                SELECT :ref,:item,COALESCE(MAX(position),0)+1 FROM manual_collection_items
                WHERE collection_id=:ref"""), data)
        elif action == 'remove':
            conn.execute(text('DELETE FROM manual_collection_items WHERE collection_id=:ref AND item_id=:item'), data)
            conn.execute(text('UPDATE directory_preferences SET cover_id=NULL WHERE target=:key AND cover_id=:item'), data)
        elif action in ('up', 'down'):
            items = row['works']
            n = items.index(item) + (1 if action == 'down' else -1)
            if not 0 <= n < len(items):
                abort(400)
            data['other'] = items[n]
            positions = dict(conn.execute(text("""SELECT item_id,position FROM manual_collection_items
                WHERE collection_id=:ref AND item_id IN (:item,:other)"""), data).tuples().all())
            if len(positions) != 2:
                abort(409)
            conn.execute(text("""UPDATE manual_collection_items SET position=CASE item_id
                WHEN :item THEN :b ELSE :a END WHERE collection_id=:ref AND item_id IN (:item,:other)"""),
                dict(data, a=positions[item], b=positions[items[n]]))
        elif action == 'edit':
            conn.execute(text('UPDATE manual_collections SET label=:label, description=:description WHERE id=:ref'),
                         dict(data, **_info()))
        elif action == 'delete' and request.form.get('confirm') == 'yes':
            conn.execute(text('DELETE FROM directory_preferences WHERE target=:key'), data)
            conn.execute(text('DELETE FROM manual_collections WHERE id=:ref'), data)
            return redirect(_url('directory_page', kind='manual'), 303)
        else:
            abort(400)
    if action == 'cover':
        return redirect(_url('collection_entry', collection_key=row['key']), 303)
    return redirect(request.full_path.rstrip('?'), 303)


@bp.route('/directory/<key>/edit/', methods=['GET', 'POST'])
def directory_edit(key):
    from .face_matching import reference_options, set_reference
    from .face_rules import Dispute
    revision = CatalogService(_database()).catalog_revision()
    row, sources = _row(key), _sources()
    if request.method == 'POST' and request.form.get('action') in ('reference','unreference','portrait'):
        if not row.get('face_items') or 'eagle' not in sources:
            abort(404)
        try:
            set_reference(_database(), row, request.form.get('observation'), request.form['action']=='unreference',
                          bool(request.form.get('cover')), revision, cover_only=request.form['action']=='portrait')
        except Dispute as exc:
            from .face_web import disputed
            return disputed(exc)
        except ValueError as exc:
            abort(409, description=str(exc))
        return redirect(_url('directory_edit',key=key,refs=1) + '#references',303)
    if request.method == 'POST':
        try:
            return _change(row, sources)
        except IntegrityError:
            abort(409, description='集合已變動或名稱重複，請重新整理。')
    pick = row['kind'] == 'manual' and request.args.get('pick') == '1'
    media = request.args.get('media', '')
    if media not in MEDIA_LABELS:
        abort(400)
    query = CatalogQuery.create(mode=current_mode(), sources=sources, media=media,
        q=request.args.get('q', ''), cursor=request.args.get('cursor', ''), limit=32,
        target='' if pick else 'collection:' + key,
        sort='manual_order' if not pick and row['kind'] == 'manual' else '')
    catalog = CatalogService(_database())
    try:
        payload = catalog.list(query, include_facets=False) if sources else dict(items=[], next_cursor=None)
    except ValueError:
        abort(400)
    items = visible_items(catalog, payload, query) if sources else []
    portraits = []
    references, more_refs = [], False
    ref_page = min(100000, max(1,request.args.get('refs',1,type=int)))
    if row['kind'] == 'people' and 'eagle' in sources:
        with _database().engine.connect() as conn:
            portraits = choices(conn, row)
            references, more_refs = reference_options(conn,row,ref_page)
    face_page = max(1, request.args.get('faces', 1, type=int))
    start = (face_page - 1) * 24
    return render_template('directory_edit.html', title='整理集合 · Flowinone', row=row, pick=pick,
                           portraits=portraits[start:start+24], face_page=face_page, more_faces=len(portraits)>start+24,
                           references=references, more_refs=more_refs, ref_page=ref_page,
                           media_labels=MEDIA_LABELS, query=query, items=items, link=_url,
                           next_cursor=payload['next_cursor'])


def _review_cards(db, row, entries):
    import json
    from .albums import album_detail_link
    from .face_matching import face_images
    from .home_scope import browse_scope
    from .person_suggestions import token
    from .video_face_candidates import _timecode

    ids = [item for item, _ in entries]
    visible, edges = browse_scope(db,row['mode'],('eagle',))
    seeds = {s['evidence']['seed'] for _,s in entries if s['evidence']['seed'] in row['face_items']}
    observations = {s['evidence'][k] for _,s in entries for k in ('reference','peer') if k in s['evidence']}
    covers = HomeDiscoveryService(db).covers([dict(key=i, sample_ids=[i]) for i in ids], ('eagle',))
    with db.engine.connect() as conn:
        images = face_images(conn,observations,visible)
        if row.get('cover_reference') in observations:
            images[row['cover_reference']] = row['reference_image']
        items = {r.id: r for r in conn.execute(text("""SELECT id,title,item_type FROM catalog_items
            WHERE id IN (SELECT value FROM json_each(:ids))"""), {'ids': json.dumps(ids+list(seeds))})}
    query = CatalogQuery.create(mode=row['mode'], sources=('eagle',))
    back = _url('collection_entry', collection_key=row['key'])
    for item, suggestion in entries:
        evidence = suggestion['evidence']
        work = items[item]
        times = []
        photo = None
        seed = evidence['seed']
        known = None
        if seed in seeds and seed in visible:
            if items[seed].item_type == 'video':
                t = evidence.get('times', [[0]])[0][0]
                known = url_for('catalog.video_watch', item_id=seed, mode=row['mode'], source='eagle',
                                t=t or 0, return_to=back)
            elif items[seed].item_type == 'album':
                known = album_detail_link(dict(id=seed), query, return_to=back)
            else:
                known = image_reader_url(seed, 'eagle', row['mode'], back)
        if work.item_type == 'video':
            def watch(t):
                return url_for('catalog.video_watch', item_id=item, mode=row['mode'], source='eagle', t=t, return_to=back)
            times = [(_timecode(t), watch(t)) for _, t, _ in evidence.get('times', [])]
            link = times[0][1] if times else watch(0)
        elif work.item_type == 'album':
            link = album_detail_link(dict(id=item), query, return_to=back)
            if evidence.get('photo') in visible and (item,evidence['photo']) in edges:
                photo = image_reader_url(evidence['photo'], 'eagle', row['mode'], back)
        else:
            link = image_reader_url(item, 'eagle', row['mode'], back)
        yield dict(title=work.title, link=link, times=times, evidence=evidence, token=token(row, item),
                   photo=photo, known=known,
                   reference=images.get(evidence.get('reference')),peer=images.get(evidence.get('peer')),
                   cover=next((v['url'] for v in covers.get(item, ())), ''))


@bp.route('/directory/<key>/suggestions/', methods=['GET', 'POST'])
def person_suggestions(key):
    from collections import Counter
    from .person_suggestions import STATUSES, review

    db = _database()
    revision = CatalogService(db).catalog_revision()
    row = _row(key, refresh=request.args.get('refresh') == '1')
    if row['kind'] != 'people' or 'suggestions' not in row:
        abort(404)
    status = request.args.get('status', 'pending')
    scope = request.args.get('credits', 'all')
    if status not in STATUSES or scope not in ('all', 'solo', 'shared'):
        abort(400)
    page = max(1, request.args.get('page', 1, type=int))
    if request.method == 'POST':
        try:
            if not request.form.getlist("selection"):
                return redirect(request.full_path.rstrip("?"), 303)
            review(db, row, request.form.getlist('selection'), request.form.get('action'), revision)
        except ValueError as exc:
            abort(409, description=str(exc))
        return redirect(_url('person_suggestions', key=key, status=status, credits=scope, page=page), 303)
    entries = [(i, s) for i, s in row['suggestions'].items() if scope == 'all' or
               s['evidence']['conflict'] == (scope == 'shared')]
    counts = Counter(s['status'] for _, s in entries)
    entries = [(i, s) for i, s in entries if s['status'] == status]
    entries.sort(key=lambda pair: (pair[1]['evidence'].get('legacy',False),
                                   pair[1]['evidence']['conflict'], pair[1]['evidence']['tier'] != 'strong',
                                   -pair[1]['evidence'].get('score', 0), pair[0]))
    pages = max(1, (len(entries) + 23) // 24)
    page = min(page, pages)
    cards = list(_review_cards(db, row, entries[(page-1)*24:page*24]))
    return render_template('person_suggestions.html', title=row['label'] + ' · 推薦作品',
                           row=decorate(db, [row], _sources())[0], cards=cards, link=_url,
                           status=status, statuses=STATUSES, counts=counts, scope=scope, pages=pages, page=page)
