"""Topic cards and durable exclusion controls."""
from collections import Counter, defaultdict
from hashlib import sha256

from flask import abort, flash, redirect, render_template, request, url_for
from sqlalchemy import bindparam, text

from src.flowinone.web.browse_sources import current_sources
from .http import _database, bp
from .presentation import _card_thumbnail
from .query import CatalogQuery
from .topic_collections import TopicCollectionService

_COUNT_UNITS = {'video': '部影片', 'album': '本圖集', 'image': '張圖片'}


def topic_url(key, sources=None):
    return url_for('catalog.navigator_page', target='collection:' + key, mode='nsfw',
                   presentation='works', source=sources)


def topic_cards(catalog, item_id, scope, *, include_parent=False):
    if scope.mode != 'nsfw' or scope.archive == 'archived':
        return []
    destination = CatalogQuery.create(mode=scope.mode, sources=scope.sources, archive=scope.archive)
    if item_id not in catalog.matching_ids(destination, [item_id]):
        return []
    with catalog.database.engine.connect() as conn:
        anchors = {item_id}
        if include_parent:
            anchors.update(conn.execute(text(
                'SELECT album_id FROM catalog_album_members WHERE member_id=:id'), {'id': item_id}).scalars())
        visible_anchors = catalog.matching_ids(destination, list(anchors)) if len(anchors) > 1 else anchors
        hits = conn.execute(text("""SELECT c.id,c.label,c.description,a.catalog_item_id AS anchor,
                i.id AS member,i.item_type,i.media_category,i.thumbnail_ref
            FROM catalog_topic_collection_items a JOIN catalog_topic_collections c ON c.id=a.collection_id
            JOIN catalog_topic_collection_items m ON m.collection_id=c.id
            JOIN catalog_items i ON i.id=m.catalog_item_id
            WHERE a.catalog_item_id IN :anchors AND a.matched=1 AND a.excluded=0
              AND m.matched=1 AND m.excluded=0
            ORDER BY c.id,i.id""").bindparams(
                bindparam('anchors', expanding=True)),
                {'anchors': sorted(visible_anchors)}).mappings().all()
    if not hits:
        return []

    visible = catalog.matching_ids(destination, sorted({row['member'] for row in hits}))
    origins = catalog.get_origins_for_items(visible, archive=scope.archive)
    members = defaultdict(dict)
    reasons = {}
    for row in hits:
        if row['member'] in visible:
            members[row['id']][row['member']] = row
        if row['anchor'] == item_id or row['id'] not in reasons:
            reasons[row['id']] = row['description'] if row['anchor'] == item_id else '所屬圖集收錄於此集合'
    cards = []
    for key, entries in members.items():
        if len(entries) < 2:
            continue
        ordered = sorted(entries, key=lambda item: sha256((key + item).encode()).digest())
        cover = None
        for candidate in ordered:
            origin = next((origins[candidate][source] for source in scope.sources
                           if source in origins.get(candidate, {})), None)
            if origin:
                cover = _card_thumbnail(entries[candidate], origin, origin.get('metadata') or {})
                if cover and '/static/default_' not in cover:
                    break
        counts = Counter(row['media_category'] for row in entries.values())
        cards.append({'id': key, 'label': entries[ordered[0]]['label'], 'url': topic_url(key, scope.sources),
                      'count_label': ' · '.join(f'{counts[kind]} {unit}' for kind, unit in _COUNT_UNITS.items()
                                               if counts[kind]),
                      'cover': cover if cover and '/static/default_' not in cover else url_for(
                          'static', filename='collection_nsfw.svg'),
                      'reason': reasons[key]})
    return cards[:3]


@bp.route('/library/collections/<key>/members/', methods=['GET', 'POST'])
def topic_collection_members(key):
    service = TopicCollectionService(_database())
    try:
        entry = service.get(key)
        if request.method == 'POST':
            action = request.form.get('action')
            if action not in {'exclude', 'restore'}:
                abort(400)
            service.exclude(key, request.form.get('item_id', ''), excluded=action == 'exclude')
            flash('已從這個 Collection 排除作品。' if action == 'exclude' else '已取消手動排除。', 'collection')
            return redirect(url_for('catalog.topic_collection_members', key=key), code=303)
    except LookupError:
        abort(404)
    return render_template('manage.html', management='topic-members', title=f'{entry.label} · Flowinone',
                           topic_collection=entry, topic_members=service.records(key),
                           topic_url=topic_url(key, current_sources()))
