"""Track within shots, then match people across local video originals."""

from collections import defaultdict
from hashlib import file_digest
from itertools import combinations
import json
from urllib.parse import urlsplit

import cv2
import numpy as np
from scipy.cluster.hierarchy import fcluster, linkage
from scipy.optimize import linear_sum_assignment
from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import connected_components
from scipy.spatial.distance import squareform
from sqlalchemy import text

from src.allinone_core.works import work_target
from .video_face_scan import checkpoint_path, collect, read_single_frame, snapshot


STRONG_DISTANCE = .40
REVIEW_DISTANCE = .50
TRACK_GAP = .51
MIN_TRACK_SAMPLES = 3
EVIDENCE_GAP = 1.5


def _iou(a, b):
    overlap = max(0, min(a[2],b[2])-max(a[0],b[0])) * max(0, min(a[3],b[3])-max(a[1],b[1]))
    return overlap / ((a[2]-a[0])*(a[3]-a[1]) + (b[2]-b[0])*(b[3]-b[1]) - overlap)


def _tracks(faces):
    frames = defaultdict(list)
    for f in faces:
        frames[f.frame_key].append(f)
    tracks, active = [], []
    previous_shot = None
    for key, detections in sorted(frames.items()):
        shot = (*key[:2], detections[0].shot)
        if shot != previous_shot:
            active = []
            previous_shot = shot
        active = [t for t in active if detections[0].time-t[-1].time <= TRACK_GAP]
        used = set()
        if active:
            cost = np.full((len(active),len(detections)), 100.)
            for i, track in enumerate(active):
                last = track[-1]
                for j, face in enumerate(detections):
                    overlap = _iou(last.box, face.box)
                    distance = 1-float(last.vector @ face.vector)
                    if distance <= .42 and (overlap >= .14 or (overlap >= .04 and distance <= .25)):
                        cost[i,j] = .65*distance + .35*(1-overlap)
            rows, cols = linear_sum_assignment(cost)
            for i,j in zip(rows,cols):
                if cost[i,j] < 100:
                    active[i].append(detections[j])
                    used.add(j)
        for j,face in enumerate(detections):
            if j not in used:
                track = [face]
                tracks.append(track)
                active.append(track)
    return tracks


def _prototype(track):
    ranked = sorted(track, key=lambda face: (-face.quality, face.time))
    representatives = []
    for face in ranked:
        if all(abs(face.time-other.time) >= .45 for other in representatives):
            representatives.append(face)
        if len(representatives) == 5:
            break
    if len(representatives) < 3:
        representatives = ranked[:3]
    vectors = np.stack([f.vector for f in representatives])
    similarity = vectors @ vectors.T
    medoid = int(similarity.mean(axis=1).argmax())
    center = vectors[similarity[medoid] >= .60].mean(axis=0)
    return center / np.linalg.norm(center)


def _units(faces):
    for track in _tracks(faces):
        if len(track) >= MIN_TRACK_SAMPLES:
            yield _prototype(track), track
        else:
            for face in track:
                yield face.vector, [face]


def _clusters(units):
    """Complete linkage within components of the largest allowed cosine radius."""
    if not units:
        return {}, {}
    vectors = np.stack([value for value,_ in units]).astype(np.float64)
    vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
    frames = [{face.frame_key for face in observations} for _,observations in units]
    possible = []
    size = len(units)
    for start in range(0, size, 256):
        distances = 1-vectors[start:start+256] @ vectors.T
        for offset, row in enumerate(distances):
            left = start+offset
            possible.extend((left, right) for right in np.flatnonzero(row[left+1:] <= REVIEW_DISTANCE) + left+1
                            if frames[left].isdisjoint(frames[right]))
    if possible:
        left, right = zip(*possible)
        graph = csr_matrix((np.ones(len(left),dtype=np.uint8),(left,right)),shape=(size,size))
        _, labels = connected_components(graph, directed=False)
    else:
        labels = np.arange(size)
    components = defaultdict(list)
    for index,label in enumerate(labels):
        components[label].append(index)
    strong, review = {}, {}
    for group in components.values():
        if len(group) == 1:
            key, = group
            strong[key] = review[key] = key
            continue
        block = vectors[group]
        distances = np.clip(1-block @ block.T,0,2)
        for i,j in combinations(range(len(group)),2):
            if not frames[group[i]].isdisjoint(frames[group[j]]):
                distances[i,j] = distances[j,i] = 2.
        tree = linkage(squareform(distances, checks=False), method='complete')
        for target, threshold in ((strong, STRONG_DISTANCE), (review, REVIEW_DISTANCE)):
            members = defaultdict(list)
            for idx,label in zip(group, fcluster(tree, threshold, criterion='distance')):
                members[label].append(idx)
            for cluster in members.values():
                target.update((index,min(cluster)) for index in cluster)
    return strong, review


def _independent(left, right):
    return left.frame_key != right.frame_key and left.digest != right.digest and (
        (left.window == right.window and left.shot != right.shot)
        or abs(left.time-right.time) >= EVIDENCE_GAP)


def _representatives(faces):
    slots = {}
    for face in sorted(faces, key=lambda f: (-f.quality, f.time)):
        slots.setdefault((face.window, face.shot, int(face.time/EVIDENCE_GAP)), face)
        if len(slots) == 30:
            break
    return tuple(slots.values())


def _evidence(left, right, threshold):
    if not left or not right:
        return ()
    distances = np.clip(1-np.stack([f.vector for f in left]) @ np.stack([f.vector for f in right]).T,0,2)
    samples = sorted((float(distances[i,j]),int(i),int(j)) for i,j in zip(*np.where(distances <= threshold+1e-7)))
    for index, (distance,i,j) in enumerate(samples):
        for earlier, a, b in samples[:index]:
            if _independent(left[a],left[i]) and _independent(right[b],right[j]):
                return ((earlier, left[a], right[b]), (distance, left[i], right[j]))
    return ()


def _source_key(url):
    if target := work_target(url):
        return target[0]
    value = urlsplit(url)
    return (value.netloc.casefold(),value.path) if value.netloc and value.path else None


def _candidates(units, labels, threshold, sources, digests):
    groups, accepted = defaultdict(lambda: defaultdict(list)), {}
    for index, (_, observations) in enumerate(units):
        for f in observations:
            groups[labels[index]][f.video].append(f)
    for members in groups.values():
        for a,b in combinations(sorted(members),2):
            if sources[a] and sources[a] == sources[b]:
                continue
            shared = digests[a] & digests[b]
            left,right = (_representatives(f for f in members[key] if f.digest not in shared) for key in (a,b))
            match = _evidence(left,right,threshold)
            if match and ((a,b) not in accepted or match[1][0] < accepted[a,b][1][0]):
                accepted[a,b] = match
    return accepted


def _match(videos, scans):
    sources = {v.id:_source_key(v.source_url) for v in videos}
    digests = {v.id:{f.digest for f in scans[v.id].observations} for v in videos}
    units = list(_units(f for v in videos for f in scans[v.id].observations))
    strong, review = _clusters(units)
    strong = _candidates(units,strong,STRONG_DISTANCE,sources,digests)
    review = _candidates(units,review,REVIEW_DISTANCE,sources,digests)
    return {**{key:('review',value) for key,value in review.items()},
            **{key:('strong',value) for key,value in strong.items()}}


def _phash(frame):
    grey = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    values = cv2.dct(cv2.resize(grey, (32,32)).astype(np.float32))[:8,:8].ravel()[1:]
    return values >= np.median(values)


def _similar_frames(ffmpeg, left, left_time, right, right_time):
    a = read_single_frame(ffmpeg, left.path, left_time)
    b = read_single_frame(ffmpeg, right.path, right_time)
    if a is None or b is None:
        return False
    return (np.abs(a.astype(np.float32)-b).mean() <= 14
            and np.count_nonzero(_phash(a) != _phash(b)) <= 11)


def _exact_duplicates(videos):
    by_size = defaultdict(list)
    for video in videos:
        by_size[video.size].append(video)
    duplicates = set()
    for group in by_size.values():
        if len(group) < 2:
            continue
        seen = set()
        for video in sorted(group, key=lambda entry:entry.key):
            with video.path.open('rb') as stream:
                digest = file_digest(stream, 'sha256').digest()
            if digest in seen:
                duplicates.add(video.id)
            seen.add(digest)
    return duplicates


def match_videos(videos, scans, ffmpeg):
    by_id = {v.id:v for v in videos}
    duplicates, repeated = _exact_duplicates(videos), set()
    verified = {}
    while True:
        candidates = _match([v for v in videos if v.id not in duplicates], scans)
        new_duplicates = set()
        for pair, (_, evidence) in candidates.items():
            left, right = (by_id[key] for key in pair)
            stamps = tuple((a.time,b.time) for _,a,b in evidence)
            cache_key = pair, stamps
            if cache_key not in verified:
                verified[cache_key] = any(_similar_frames(ffmpeg,left,t1,right,t2) for t1,t2 in stamps)
            if not verified[cache_key]:
                continue
            repeated.add(pair)
            if abs(left.duration-right.duration) > max(.3, .01*min(left.duration,right.duration)):
                continue
            ratios = (.08,.20,.32,.44,.56,.68,.80,.92)
            if sum(_similar_frames(ffmpeg,left,left.duration*p,right,right.duration*p) for p in ratios) >= 6:
                new_duplicates.add(max((left,right),key=lambda v:v.key).id)
        if not new_duplicates:
            return {key:value for key,value in candidates.items() if key not in repeated}, duplicates
        duplicates.update(new_duplicates)


def _publish(conn, signature, videos, scans, matches, duplicates):
    keys = [v.id for v in videos]
    # Remove stale relations to unselected peers as soon as a selected original changes.
    conn.execute(text("""DELETE FROM catalog_video_face_matches
        WHERE left_id IN (SELECT value FROM json_each(:selected))
          AND right_id IN (SELECT value FROM json_each(:selected))"""), {'selected':json.dumps(keys)})
    for v in videos:
        previous = conn.execute(text("""SELECT library,source_key,source_revision FROM catalog_video_face_scans
            WHERE video_id=:id"""), {'id':v.id}).first()
        if v.id in duplicates or previous and tuple(previous) != (signature,v.key,v.revision):
            conn.execute(text("DELETE FROM catalog_video_face_matches WHERE left_id=:id OR right_id=:id"), {'id':v.id})
    rows = [{'id':v.id,'signature':signature,'key':v.key,'revision':v.revision,
             'status':'duplicate' if v.id in duplicates else 'ready' if scans[v.id].observations else 'no_face',
             'frames':scans[v.id].frames,'faces':len(scans[v.id].observations)} for v in videos]
    conn.execute(text("""INSERT INTO catalog_video_face_scans
            (video_id,library,source_key,source_revision,status,frames,faces)
        VALUES (:id,:signature,:key,:revision,:status,:frames,:faces)
        ON CONFLICT(video_id) DO UPDATE SET library=excluded.library,source_key=excluded.source_key,
            source_revision=excluded.source_revision,status=excluded.status,frames=excluded.frames,faces=excluded.faces
    """), rows)
    if matches:
        conn.execute(text("""INSERT INTO catalog_video_face_matches(left_id,right_id,tier,evidence_json)
            VALUES(:left,:right,:tier,:evidence)"""),
            [{'left':a,'right':b,'tier':tier,'evidence':json.dumps([
                [round(x.time,3),round(y.time,3),round(distance,6)] for distance,x,y in evidence
            ])} for (a,b),(tier,evidence) in matches.items()])


def refresh_video_face_groups(database, choices, model_dir, ffmpeg, workers, progress):
    from filelock import FileLock

    with database.engine.connect() as conn:
        conn.exec_driver_sql('BEGIN')
        initial = snapshot(database, conn, choices)
    signature,images,videos = initial
    checkpoint = checkpoint_path(database, signature)
    if checkpoint.resolve().is_relative_to(images.parent):
        raise ValueError('影片人臉掃描暫存必須位於 Eagle 資源庫外。')
    checkpoint.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with FileLock(checkpoint.with_suffix('.lock'), timeout=0):
        scans = collect(videos, checkpoint, model_dir, ffmpeg, workers, progress)
        matches, duplicates = match_videos(videos, scans, ffmpeg)
        with database.write_transaction() as conn:
            conn.exec_driver_sql('BEGIN IMMEDIATE')
            if snapshot(database, conn, choices) != initial:
                raise ValueError('掃描期間原檔或索引已更新，請重跑更新的影片。')
            _publish(conn, signature, videos, scans, matches, duplicates)
        checkpoint.unlink(missing_ok=True)
    return {'videos':len(videos),'frames':sum(s.frames for s in scans.values()),
            'no_face':sum(not s.observations for s in scans.values()),'duplicates':len(duplicates),
            'strong':sum(tier == 'strong' for tier,_ in matches.values()),
            'review':sum(tier == 'review' for tier,_ in matches.values())}
