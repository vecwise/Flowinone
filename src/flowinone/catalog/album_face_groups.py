"""Match album profiles and publish local browsing assignments as one transaction."""

from collections import Counter
from hashlib import sha256
import json

from sqlalchemy import text

from src.allinone_core.vision.albums import complete_groups, supported_pairs
from .album_face_scan import collect, snapshot


def group_profiles(profiles):
    ready = {key: profile for key, profile in profiles.items() if profile.status == 'ready'}
    edges = ((left, right) for _, _, left, right in supported_pairs(ready))
    result = {}
    for group in complete_groups(ready, edges):
        group_id = sha256(json.dumps(sorted(group)).encode()).hexdigest()[:32]
        result.update(dict.fromkeys(group, group_id))
    return result


def refresh_album_face_groups(database, model_dir, samples, workers, progress):
    from filelock import FileLock

    from .browse import CatalogService

    with database.engine.connect() as conn:
        conn.exec_driver_sql('BEGIN')
        initial = snapshot(database, conn)
    signature, images, _ = initial
    checkpoint = database.path.parent / 'album-face-work' / f'{signature}.sqlite3'
    if database.path.is_relative_to(images.parent) or checkpoint.resolve().is_relative_to(images.parent):
        raise ValueError('人臉掃描的暫存必須放在 Eagle 資料庫外。')
    checkpoint.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with FileLock(checkpoint.with_suffix('.lock'), timeout=0):
        profiles = collect(initial, model_dir, samples, workers, progress, checkpoint=checkpoint)
        photos = sum(profile.scanned for profile in profiles.values())
        errors = sum(profile.errors for profile in profiles.values())
        if photos and errors == photos:
            raise ValueError('未能讀取任何原圖，保留目前的同群相簿結果。')
        assignment = group_profiles(profiles)
        rows = [{'album': album, 'library': signature, 'group': assignment.get(album),
                 'status': 'grouped' if album in assignment else
                           'unmatched' if profile.status == 'ready' else profile.status,
                 'scanned': profile.scanned, 'usable': profile.usable,
                 'dominant': profile.dominant, 'errors': profile.errors}
                for album, profile in profiles.items()]
        with database.write_transaction() as conn:
            conn.exec_driver_sql('BEGIN IMMEDIATE')
            if snapshot(database, conn) != initial:
                raise ValueError('掃描期間相簿索引已變動。請重跑以更新變動的相簿。')
            conn.execute(text('DELETE FROM catalog_album_face_profiles WHERE library=:library'),
                         {'library': signature})
            if rows:
                conn.execute(text("""INSERT INTO catalog_album_face_profiles
                    (album_id,library,group_id,status,scanned,usable,dominant,errors)
                    VALUES(:album,:library,:group,:status,:scanned,:usable,:dominant,:errors)"""), rows)
            for album, profile in profiles.items():
                if album in assignment and getattr(profile, 'portrait', None):
                    conn.exec_driver_sql('INSERT INTO album_face_crops VALUES(?,?,?,?,?,?)',
                                         (album, *profile.portrait))
            CatalogService.mark_browse_data_changed(database, connection=conn)
        checkpoint.unlink(missing_ok=True)
    return {'albums': len(profiles), 'groups': len(set(assignment.values())),
            'photos': photos, 'errors': errors,
            'status': dict(sorted(Counter(row['status'] for row in rows).items()))}
