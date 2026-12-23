"""Build scoped suggestions from direct evidence. Only a review can create a credit."""
from collections import defaultdict
from hashlib import sha256
import json

from sqlalchemy import text

from src.flowinone.identifiers import new_id, utc_now_text
from .browse import CatalogService
from .user_state import user_state_transaction
from .video_face_candidates import SOURCE_REVISION

STATUSES = {'pending': '待確認', 'deferred': '稍後確認', 'rejected': '已排除', 'accepted': '已加入'}


def _pairs(conn, library, visible):
    albums = defaultdict(list)
    for item, group in conn.execute(text("""SELECT album_id,group_id FROM catalog_album_face_profiles
            WHERE library=:library AND status='grouped' AND group_id IS NOT NULL ORDER BY album_id"""),
            {'library': library}):
        if item in visible:
            albums[group].append(item)
    for items in albums.values():
        for seed in items:
            for item in items:
                if seed != item:
                    yield seed, item, dict(kind='album', tier='strong')
    valid = set(conn.execute(text(f"""SELECT s.video_id FROM catalog_video_face_scans s
        JOIN catalog_items i ON i.id=s.video_id
        JOIN catalog_origins o ON o.catalog_item_id=s.video_id AND o.source_key=s.source_key
        WHERE s.library=:library AND s.status='ready' AND s.source_revision=({SOURCE_REVISION})
        AND o.source_kind='eagle' AND o.stale=0"""), {'library': library}).scalars()) & visible.keys()
    for left, right, tier, data in conn.exec_driver_sql('SELECT left_id,right_id,tier,evidence_json FROM catalog_video_face_matches'):
        if left in valid and right in valid:
            times = json.loads(data)
            if times:
                yield left, right, dict(kind='video', tier=tier, times=times)
                yield right, left, dict(kind='video', tier=tier, times=[[b,a,d] for a,b,d in times])


def add_suggestions(conn, rows, owners, visible, edges):
    library = conn.exec_driver_sql("SELECT source_signature FROM catalog_sync_state WHERE source_kind='eagle'").scalar()
    if not library:
        return
    decisions = {}
    for target, item, status, raw, stamp in conn.exec_driver_sql(
            'SELECT target,item_id,status,evidence_json,reviewed_at FROM person_work_suggestions'):
        if target not in rows or item not in visible:
            continue
        decisions[target, item] = status
        if status == 'accepted' and item in rows[target]['members']:
            rows[target]['suggestions'][item] = dict(status=status, evidence=json.loads(raw), stamp=stamp)

    def offer(key, seed, item, evidence):
        row = rows[key]
        if item in row['face_items']:
            return
        status = decisions.get((key, item), 'pending')
        if status == 'accepted':
            return
        conflict = bool(owners.get(item))
        evidence = dict(evidence, seed=seed, conflict=conflict, library=library)
        candidates = row['suggestions']
        rank = (evidence['kind']=='cluster', evidence['kind']=='face', evidence['tier'] == 'strong', evidence.get('score', 0), seed)
        if item not in candidates or rank > candidates[item]['rank']:
            candidates[item] = dict(status=status, evidence=evidence, rank=rank)

    for seed, item, evidence in _pairs(conn, library, visible):
        keys = owners.get(seed, ())
        if len(keys) == 1:
            key = next(iter(keys))
            if decisions.get((key, seed)) != 'accepted':
                # Legacy matches are evidence for review only. They never create references.
                offer(key, seed, item, dict(evidence,legacy=True))
    from .face_matching import match
    match(conn, rows, owners, visible, edges, decisions, offer)
    for row in rows.values():
        row['pending'] = sum(s['status'] == 'pending' for s in row['suggestions'].values())


def token(row, item):
    payload = [row['key'], item, row['suggestions'][item]]
    return sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def ensure_person(conn, row, now):
    ref = row['ref']
    if not ref.startswith('field-'):
        return ref
    # Preserve the existing directory URL, favorites and manual cover on promotion.
    person = conn.execute(text("SELECT id FROM people WHERE json_extract(metadata_json,'$.directory_ref')=:ref"),
                          {'ref': ref}).scalar()
    if not person:
        person = new_id()
        conn.exec_driver_sql("INSERT INTO people(id,display_name,status,metadata_json,created_at,updated_at) VALUES(?,?,'named',?,?,?)",
                             (person, row['label'], json.dumps({'directory_ref': ref}), now, now))
    return person


def review(db, row, tokens, action, revision):
    selected = {token(row, item): item for item in row['suggestions']}
    if not tokens or len(tokens) > 24 or action not in STATUSES or not set(tokens) <= selected.keys():
        raise ValueError('請重新選取目前可見的推薦。')
    now = utc_now_text()
    with user_state_transaction(db) as conn:
        conn.exec_driver_sql('BEGIN IMMEDIATE')
        if CatalogService(db).catalog_revision() != revision:
            raise ValueError('作品已變更，請重新整理。')
        for value in set(tokens):
            item = selected[value]
            suggestion = row['suggestions'][item]
            evidence = suggestion['evidence']
            from .face_rules import record
            record(conn,row['mode'],action,target=row['key'],item=item,previous=suggestion['status'])
            person = None
            if suggestion['status'] == 'accepted':
                if action != 'pending':
                    raise ValueError('請先撤銷加入。')
                previous = conn.exec_driver_sql("""SELECT person_id,reviewed_at FROM person_work_suggestions
                    WHERE target=? AND item_id=? AND status='accepted'""", (row['key'], item)).one()
                conn.exec_driver_sql("""DELETE FROM item_people WHERE catalog_item_id=? AND person_id=?
                    AND source='user' AND created_at=?""", (item, *previous))
            elif action == 'accepted':
                from .person_registry import register
                person = register(conn,row['mode'],row['key'],row['label'])
                conn.exec_driver_sql("""INSERT INTO item_people(catalog_item_id,person_id,source,created_at)
                    VALUES(?,?,'user',?)""", (item, person, now))
            conn.exec_driver_sql("""INSERT OR REPLACE INTO person_work_suggestions
                (target,item_id,person_id,status,evidence_json,reviewed_at) VALUES(?,?,?,?,?,?)""",
                (row['key'], item, person, action, json.dumps(evidence), now))
