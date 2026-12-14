"""Read eligible face candidates and present their paired playback timestamps."""

import json

from flask import url_for
from sqlalchemy import text

from .targets import BrowseTargetService


SOURCE_REVISION = "COALESCE(json_extract(o.metadata_json,'$.source_fingerprint'), i.content_fingerprint, i.source_updated_at, '')"


def _timecode(seconds):
    whole, milliseconds = divmod(round(seconds * 1000), 1000)
    hours, rest = divmod(whole, 3600)
    minutes, seconds = divmod(rest, 60)
    prefix = f'{hours}:' if hours else ''
    return f'{prefix}{minutes:02d}:{seconds:02d}.{milliseconds:03d}'


def video_face_candidates(service, item_id, scope, return_to=None):
    if 'eagle' not in scope.sources or not service._eagle_allowed():
        return []
    library = BrowseTargetService(service.database).eagle_library()
    params = {'item':item_id, 'library':library}
    with service.database.engine.connect() as conn:
        rows = conn.execute(text(f"""
            WITH peers AS (
                SELECT right_id AS id,tier,evidence_json,0 AS flipped
                    FROM catalog_video_face_matches WHERE left_id=:item
                UNION ALL
                SELECT left_id AS id,tier,evidence_json,1 AS flipped
                    FROM catalog_video_face_matches WHERE right_id=:item
            ), valid AS (
                SELECT s.video_id,i.title FROM catalog_video_face_scans s
                JOIN catalog_origins o ON o.catalog_item_id=s.video_id AND o.source_key=s.source_key
                JOIN catalog_items i ON i.id=s.video_id
                WHERE s.library=:library AND s.status='ready' AND s.source_revision=({SOURCE_REVISION})
                  AND i.is_deleted=0 AND i.item_type='video' AND o.source_kind='eagle' AND o.stale=0
                  AND (s.video_id=:item OR s.video_id IN (SELECT id FROM peers))
            )
            SELECT p.id,p.tier,p.evidence_json,p.flipped,v.title
            FROM peers p JOIN valid v ON v.video_id=p.id
            WHERE EXISTS (SELECT 1 FROM valid WHERE video_id=:item)
        """), params).mappings().all()
    if not rows:
        return []
    visible = service.matching_ids(scope, [row['id'] for row in rows])
    groups = {'strong': [], 'review': []}
    for row in rows:
        if row['id'] not in visible:
            continue
        times = []
        for left, right, distance in json.loads(row['evidence_json']):
            current, peer = (right,left) if row['flipped'] else (left,right)
            times.append({'current':current, 'current_label':_timecode(current), 'peer_label':_timecode(peer),
                          'distance':distance, 'url':url_for('catalog.video_watch', item_id=row['id'],
                          mode=scope.mode, source=scope.sources, archive=scope.archive if scope.archive != 'active' else None,
                          return_to=return_to, t=peer)})
        if times:
            groups[row['tier']].append({'id':row['id'], 'title':row['title'], 'times':times,
                                        'distance':max(row['distance'] for row in times)})
    return [{'label':label, 'tier':tier,
             'items':sorted(groups[tier],key=lambda row:(row['distance'],row['title'],row['id']))}
            for tier,label in (('strong','強候選'),('review','待複核')) if groups[tier]]
