"""Complete, scoped directories. Only hand-picked lists own member rows."""
from collections import Counter, OrderedDict, defaultdict
from hashlib import sha256
import json
from threading import RLock
from weakref import WeakKeyDictionary

from flask import g, has_request_context
from sqlalchemy import text

from .aliases import AliasMap, normalized
from .browse import CatalogService
from .collections import Collection
from .home_discovery import HomeDiscoveryService
from .home_modes import HOME_MODES
from .home_scope import browse_scope
from .person_portraits import apply_portraits, assign_candidates
from .query import CATALOG_SOURCES

_CACHE = WeakKeyDictionary()
_LOCK = RLock()

KINDS = {'people': '人物', 'studios': 'Studio', 'series': '系列', 'topics': '主題',
         'countries': '國家／地區', 'manual': '手動集合', 'smart': '智慧集合', 'favorites': '已收藏集合'}
FIELDS = {'people': ('people', 'artist', 'author'), 'studios': ('studio',),
          'series': ('series',), 'topics': ('topics', 'genre'), 'countries': ('country',)}


def _links(conn, kind, mode, aliases):
    if kind == 'manual':
        yield from conn.execute(text("""SELECT m.id,m.label,l.item_id FROM manual_collections m
            LEFT JOIN manual_collection_items l ON l.collection_id=m.id WHERE m.mode=:mode
            ORDER BY l.position"""), {'mode': mode})
        return
    identities = defaultdict(list)
    if kind == 'people':
        refs_by_id = {}
        for ref, name, metadata in conn.execute(text('SELECT id,display_name,metadata_json FROM people ORDER BY id')):
            refs_by_id[ref] = json.loads(metadata).get('directory_ref', ref)
            if name:
                identities[normalized(aliases.canonical('people', name))].append(refs_by_id[ref])
        for ref, name, item in conn.execute(text("""SELECT p.id,p.display_name,ip.catalog_item_id
                FROM people p JOIN item_people ip ON ip.person_id=p.id""")):
            ref = refs_by_id[ref]
            label = aliases.canonical('people', name or '') or '未命名人物'
            if aliases.known('people', name):
                ref = identities[normalized(label)][0]
            yield ref, label, item
    if kind == 'series':
        yield from conn.execute(text("""SELECT s.id,s.label,m.catalog_item_id FROM catalog_series s
            JOIN catalog_series_members m ON m.series_id=s.id"""))
    if kind == 'topics' and mode == 'nsfw':
        yield from conn.execute(text("""SELECT t.id,t.label,m.catalog_item_id FROM catalog_topic_collections t
            JOIN catalog_topic_collection_items m ON m.collection_id=t.id WHERE m.matched AND NOT m.excluded"""))
    fields = [f for f in FIELDS[kind] if f in HOME_MODES[mode]['fields'] or kind == 'countries']
    rows = conn.execute(text("""SELECT v.catalog_item_id,v.field_key,j.value FROM catalog_field_values v
        JOIN json_each(v.values_json) j WHERE v.field_key IN (SELECT value FROM json_each(:fields))
        AND (v.source='user' OR NOT EXISTS (SELECT 1 FROM catalog_field_values u
            WHERE u.catalog_item_id=v.catalog_item_id AND u.field_key=v.field_key AND u.source='user'))"""),
        {'fields': json.dumps(fields)})
    for item, _, value in rows:
        label = aliases.canonical('people', value) if kind == 'people' else value.strip()
        if not label:
            continue
        name = normalized(label)
        refs = identities.get(name, [])
        # An ambiguous text credit cannot identify either of two namesakes.
        ref = refs[0] if len(refs) == 1 or (refs and aliases.known('people', label)) else (
            'field-' + sha256(name.encode()).hexdigest()[:32])
        yield ref, label, item


def directory(database, kind, mode, sources, *, refresh=False):
    if kind not in KINDS or mode not in HOME_MODES or kind in ('smart', 'favorites'):
        raise LookupError(kind)
    cache = g.setdefault('directory_rows', {}) if has_request_context() else {}
    context = (database.path, kind, mode, tuple(sources))
    if not refresh and context in cache:
        return cache[context]
    # A new request for sorting, paging or opening a card shares the same projection.
    # Keep the order and member sets immutable to callers. Preferences are overlaid separately.
    catalog = CatalogService(database)
    revision = (catalog.catalog_revision(), catalog._eagle_allowed() if 'eagle' in sources else False)
    key = (kind, mode, tuple(sources))
    with _LOCK:
        recent = _CACHE.setdefault(database, OrderedDict())
        hit = recent.get(key)
        if not refresh and hit and hit[0] == revision:
            recent.move_to_end(key)
            cache[context] = hit[1]
            return hit[1]
    rows = _build(database, kind, mode, sources)
    with _LOCK:
        recent[key] = revision, rows
        recent.move_to_end(key)
        while len(recent) > 3:
            recent.popitem(last=False)
    cache[context] = rows
    return rows


def _build(database, kind, mode, sources):
    visible, edges = browse_scope(database, mode, sources) if sources else ({}, ())
    parents = defaultdict(set)
    if kind != 'manual':
        for parent, member in edges:
            if parent in visible and visible[parent]['item_type'] == 'album':
                parents[member].add(parent)
    rows = {}
    with database.engine.connect() as conn:
        descriptions = dict(conn.execute(text('SELECT id,description FROM manual_collections')).tuples().all()) if kind == 'manual' else {}
        aliases = AliasMap(conn)
        variants = defaultdict(list)
        if kind == 'people':
            for alias in aliases.rows:
                if alias['kind'] == 'people':
                    variants[alias['canonical_normalized']].append(alias['alias_label'])
        for ref, label, item in _links(conn, kind, mode, aliases):
            if kind != 'manual' and item not in visible:
                continue
            key = f'dir-{kind}-{mode}-{ref}'
            if key not in rows:
                rows[key] = dict(key=key, label=label, kind=kind, mode=mode, ref=ref, members=set(),
                                 description=descriptions.get(ref, ''), aliases=variants.get(normalized(label), []))
            if item in visible:
                rows[key]['members'].add(item)
                if kind == 'manual':
                    rows[key].setdefault('ordered', []).append(item)
        for row in rows.values():
            members = row['members']
            works = row.pop('ordered', []) if kind == 'manual' else [
                i for i in members if not parents.get(i, set()).intersection(members)]
            if kind != 'manual':
                works.sort(key=lambda i: (bool(visible[i]['thumbnail_ref']), visible[i]['added_at'] or '', i), reverse=True)
            row.update(count=len(works), sample_ids=works[:6], works=works,
                       counts=Counter(visible[i]['category'] for i in works),
                       recent=max((visible[i]['added_at'] or '' for i in works), default=''))
        if kind == 'people':
            ids = dict(conn.exec_driver_sql('SELECT target,person_id FROM person_directory_keys WHERE mode=?',
                                             (mode,)).all())
            for key,row in rows.items():
                row['person_id'] = ids.get(key)
        if kind == 'people' and 'eagle' in sources:
            owners = assign_candidates(conn, rows, visible, edges)
            _portraits(conn, rows, owners)
            from .person_suggestions import add_suggestions
            for row in rows.values():
                row["suggestions"] = {}
            add_suggestions(conn, rows, owners, visible, edges)
    return rows


def _portraits(conn, rows, owners):
    for crop in conn.execute(text("""SELECT c.*,o.catalog_item_id photo FROM album_face_crops c
        JOIN catalog_album_face_profiles p ON p.album_id=c.album_id
        JOIN catalog_origins o ON o.source_kind='eagle' AND o.source_key=c.photo_key AND o.stale=0
        JOIN catalog_album_members m ON m.album_id=c.album_id AND m.member_id=o.catalog_item_id
        WHERE p.library=(SELECT source_signature FROM catalog_sync_state WHERE source_kind='eagle')
        ORDER BY c.quality DESC""")):
        people = owners.get(crop.album_id, set())
        if len(people) == 1 and owners.get(crop.photo) == people:
            row = rows[next(iter(people))]
            row.setdefault("portrait", (crop.photo, crop.x, crop.y, crop.zoom))


def resolve(database, key, sources=None, *, refresh=False):
    if sources is None:
        from src.flowinone.web.browse_sources import current_sources
        sources = current_sources() if has_request_context() else CATALOG_SOURCES
    parts = key.split('-', 3)
    if len(parts) != 4:
        raise LookupError(key)
    row = directory(database, parts[1], parts[2], sources, refresh=refresh).get(key)
    if not row:
        raise LookupError(key)
    return row


def definition(database, key):
    row = resolve(database, key)
    return Collection(key, row['label'], row['mode'], row['description'], (), '')


def decorate(database, rows, sources):
    with database.engine.connect() as conn:
        prefs = {p.target: p for p in conn.execute(text('SELECT * FROM directory_preferences'))}
    rows = [dict(row) for row in rows]
    for row in rows:
        pref = prefs.get(row['key'])
        row['favorite'] = bool(pref and pref.favorite)
        candidates = []
        if pref and pref.cover_id in row.get('members', {}):
            candidates.append((pref.cover_id, pref.x, pref.y, pref.zoom))
        if 'portrait' in row:
            candidates.append(row['portrait'])
        row['frames'] = candidates
        row['sample_ids'] = list(dict.fromkeys([c[0] for c in candidates] + list(row['sample_ids'])))
    covers = HomeDiscoveryService(database).covers(rows, sources)
    eligible = []
    for row in rows:
        cover = next(iter(covers.get(row['key'], [])), None)
        row['cover'] = cover['url'] if cover else ''
        row['frame'] = next((c[1:] for c in row['frames'] if cover and c[0] == cover['id']), (50, 50, 1))
        pref = prefs.get(row['key'])
        if row.get('face_items') and not (cover and pref and pref.cover_id == cover['id']):
            eligible.append(row)
    if eligible and 'eagle' in sources:
        with database.engine.connect() as conn:
            apply_portraits(conn, eligible)
    return rows
