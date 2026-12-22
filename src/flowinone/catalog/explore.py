"""Read-only similarity search using the current catalog and Eagle observations."""
from collections import defaultdict
from dataclasses import replace
import json

from sqlalchemy import text

from .aliases import AliasMap
from .directories import _links
from .face_index import LIVE, LIVE_INPUTS, MODEL
from .face_matching import STRONG, face_images
from .home_scope import browse_scope
from .presentation import visible_items
from .visual_index import nearest


def _works(service, query, ids):
    if not ids:
        return []
    page = service.list(replace(query, limit=len(ids)), candidate_ids=tuple(ids),
                        include_facets=False, include_total=False)
    by_id = {item['id']: item for item in page['items']}
    rows = [by_id[key] for key in ids if key in by_id]
    return [dict(id=r['id'], title=r['title'], thumbnail_ref=r['thumbnail_ref'],
                 reader_uri=r['reader_uri'], launch_uri=r['launch_uri'])
            for r in visible_items(service, {'items': rows}, query)]


def _references(conn, mode, visible, edges):
    # Only manual references with a still-visible credit can supply a name.
    credits = defaultdict(dict)
    for ref, label, item in _links(conn, 'people', mode, AliasMap(conn)):
        if item in visible:
            credits[item][f'dir-people-{mode}-{ref}'] = label
    inherited = defaultdict(dict)
    for album, member in edges:
        if member in visible and member not in credits and album in credits:
            inherited[member].update(credits[album])
    credits.update(inherited)
    refs = defaultdict(dict)
    for face, item, target in conn.exec_driver_sql("""SELECT r.face_id,f.item_id,r.target
            FROM person_face_references r JOIN face_observations f ON f.id=r.face_id"""):
        if target in credits.get(item, {}):
            refs[face][target] = credits[item][target]
    return {face: next(iter(names.items())) for face, names in refs.items() if len(names) == 1}


def _faces(conn, query, visible, edges, seeds, selected, include):
    import numpy as np

    from .face_identity import assignments
    refs = _references(conn, query.mode, visible, edges)
    members = assignments(conn,query.mode,visible)
    people = {f'dir-people-{query.mode}-{ref}':label for ref,label,item in
              _links(conn, 'people', query.mode, AliasMap(conn)) if item in visible}
    excluded = set()
    for face, row in members.items():
        if row.excluded:
            excluded.add(face)
        elif row.target in people:
            refs[face] = (row.target, people[row.target])
        elif row.label:
            refs.setdefault(face,(row.cluster,row.label))
    sql = 'SELECT f.id,f.item_id,f.embedding' + LIVE
    params = {'model': MODEL, 'ids': json.dumps(sorted(seeds))}

    def same_person(a, b, score):
        if a in refs and b in refs:
            return refs[a] == refs[b]
        if a in members and b in members:
            return members[a].cluster == members[b].cluster
        return score >= STRONG

    choices = {}
    for face, item, blob in conn.execute(text(sql + """
            AND f.item_id IN (SELECT value FROM json_each(:ids)) ORDER BY f.quality DESC,f.id"""), params):
        if face in excluded:
            continue
        v = np.frombuffer(blob, '<f4')
        if not any(same_person(face, key, v @ other) for key, other in choices.items()):
            choices[face] = v
    if selected and selected not in choices:
        raise LookupError(selected)
    if len(choices) == 1:
        selected = next(iter(choices))
    result = dict(choices=face_images(conn, choices, visible), selected=selected, groups=[])
    if not choices:
        result['analyzed'] = bool(conn.execute(text('SELECT 1' + LIVE_INPUTS +
            ' AND s.item_id IN (SELECT value FROM json_each(:ids)) LIMIT 1'), params).scalar())
    if not selected:
        return result

    anchor = choices[selected]
    matches = []
    for batch in conn.execute(text(sql), params).partitions(1024):
        rows = [r for r in batch if r.item_id in visible and r.item_id not in seeds and r.id not in excluded]
        if not rows:
            continue
        vectors = np.stack([np.frombuffer(r.embedding, '<f4') for r in rows])
        for n, score in enumerate(vectors @ anchor):
            peer = rows[n]
            same = same_person(selected, peer.id, score)
            if (include or not same) and score > 0:
                matches.append((float(score), peer.id, peer.item_id, vectors[n].copy()))
        matches.sort(key=lambda m: (-m[0], m[1]))
        del matches[512:]

    # Group only this result set. A temporary group never creates a person or credit.
    items = list(dict.fromkeys(item for _, _, item, _ in matches))[:96]
    groups = []
    for _, face, item, vector in matches:
        if item not in items:
            continue
        group = next((g for g in groups if same_person(face, g['face'], vector @ g['vector'])), None)
        if group is None:
            if len(groups) >= 36:
                continue
            group = dict(face=face, name=refs.get(face), vector=vector, ids=[])
            groups.append(group)
        if item not in group['ids']:
            group['ids'].append(item)
    images = face_images(conn, {g['face'] for g in groups}, visible)
    result['groups'] = [dict(image=images[g['face']], label=g['name'][1] if g['name'] else '未確認人物',
                             ids=g['ids']) for g in groups if g['ids']]
    result['ids'] = items
    return result


def explore(service, context, item_id, kind, selected='', include=False):
    allowed = ('eagle',) if kind == 'faces' else ('local', 'eagle')
    sources = tuple(s for s in context.sources if s in allowed)
    if not sources or kind not in ('faces', 'visual', 'copies'):
        raise LookupError(item_id)
    query = replace(context, sources=sources, channel='', target='', folder='', album_reading=False)
    visible, edges = browse_scope(service.database, query.mode, sources)
    if item_id not in visible:
        raise LookupError(item_id)
    album = visible[item_id]['item_type'] == 'album'
    seeds = {i for parent, i in edges if parent == item_id and i in visible
             and visible[i]['item_type'] == 'image'} if album else {item_id}
    with service.database.engine.connect() as conn:
        if kind == 'faces':
            result = _faces(conn, query, visible, edges, seeds, selected, include)
        else:
            if album and not selected:
                origin = service.get_origin(item_id, 'eagle')
                cover = (origin or {}).get('metadata', {}).get('cover_item_id')
                selected = cover if cover in seeds else min(seeds, default='')
            seed = selected or item_id
            if seed not in seeds or visible[seed]['item_type'] != 'image':
                raise LookupError(seed)
            scores = nearest(conn, sources, visible, seed, kind == 'copies')
            if scores is None and kind == 'copies' and 'local' in sources:
                from .similarity import CatalogSimilarityService
                legacy = CatalogSimilarityService(service.database).similar_images(seed, limit=40)
                if legacy['analyzed']:
                    scores = {r['id']: 1 if r['match_type'] == 'duplicate' else -r['distance']
                              for r in legacy['items'] if r['id'] in visible}
            result = dict(ids=list(scores or {}), analyzed=scores is not None, selected=seed,
                          choices={i: visible[i]['thumbnail_ref'] for i in sorted(seeds)} if album else {})
    result['items'] = _works(service, query, result.pop('ids', []))
    if kind == 'copies':
        for item in result['items']:
            score = scores[item['id']]
            item['recommendation_reason'] = '完全相同檔案' if score == 1 else f'近似圖片 · 相差 {-score} 位元'
    if kind == 'faces':
        available = {item['id'] for item in result['items']}
        for group in result['groups']:
            group['ids'] = [i for i in group['ids'] if i in available]
        result['groups'] = [g for g in result['groups'] if g['ids']]
    return result


def analysis_target(db, mode, sources, item_id, kind):
    for source in sources:
        if source not in ('eagle', 'local'):
            continue
        visible, _ = browse_scope(db, mode, (source,))
        media = visible.get(item_id, {}).get('item_type')
        if ((kind == 'faces' and source == 'eagle' and media in ('image', 'album', 'video'))
                or (kind == 'visual' and media == 'image')):
            return dict(mode=mode, source=source, item_id=item_id, kind=kind)
    raise LookupError(item_id)


def analyze(db, mode, source, item_id, kind):
    # Revalidate visibility after the queue wait, before reading any source files.
    analysis_target(db, mode, (source,), item_id, kind)
    if kind == 'faces':
        import os
        import shutil
        from pathlib import Path
        from filelock import FileLock
        from .face_index import refresh
        directory = os.environ.get('FLOWINONE_FACE_MODEL_DIR') or Path.home() / '.insightface/models/buffalo_l'
        with FileLock(str(db.path) + '.faces.lock', timeout=0):
            stats = refresh(db, mode, directory, 1, shutil.which('ffmpeg'), lambda *_: None, item_id=item_id)
        if stats.get('errors') and not stats.get('observations'):
            raise ValueError('無法分析人臉')
    else:
        from .visual_index import encoder, refresh
        stats = refresh(db, source, encoder(), lambda *_: None, item_id=item_id)
        if stats['failed'] or not (stats['indexed'] or stats['skipped']):
            raise ValueError('無法分析原圖')
