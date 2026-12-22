"""Prioritize inconsistent clusters without inferring identity or changing credits."""
from collections import OrderedDict
from hashlib import sha256
import json
from threading import Lock

from src.flowinone.identifiers import utc_now_text
from .face_matching import REVIEW

# Face IDs include the model, source version and crop. Cache counts only, never
# embeddings or labels. Scoping happens before we fingerprint visible members.
_COUNTS = OrderedDict()
_LOCK = Lock()


def membership(group):
    return sha256(json.dumps([f.id for f in group['faces']]).encode()).hexdigest()


def decide(conn, mode, group, signature, decision):
    if not group['faces'] or membership(group) != signature:
        raise ValueError('群組成員已變更，請重新載入後再複核。')
    conn.exec_driver_sql("""INSERT INTO face_reviews VALUES(?,?,?,?,?)
        ON CONFLICT(mode,cluster) DO UPDATE SET membership=excluded.membership,
        decision=excluded.decision,updated_at=excluded.updated_at""",
        (mode, group['id'], signature, decision, utc_now_text()))


def _compare(matrix):
    """Evaluate each unordered pair once, in bounded blocks."""
    import numpy as np

    low = np.zeros(len(matrix), dtype=np.int64)
    for start in range(0, len(matrix), 256):
        stop = min(start + 256, len(matrix))
        pairs = matrix[start:stop] @ matrix[:stop].T < REVIEW
        pairs[:, start:] = np.tril(pairs[:, start:], k=-1)
        low[start:stop] += pairs.sum(axis=1)
        low[:stop] += pairs.sum(axis=0)
    return int(low.sum() // 2), low.tolist()


def _measure(conn, todo, detailed):
    import numpy as np

    # As in the initial library audit, omit the highest-quality anchor. A high
    # match to that one face can mask disagreement between other members.
    ids = [r.id for _, g in todo for r in g['faces'][1:]]
    blobs = dict(conn.exec_driver_sql("""SELECT id,embedding FROM face_observations
        WHERE id IN (SELECT value FROM json_each(?))""", (json.dumps(ids),)).tuples().all())
    for cache_key, group in todo:
        others = group['faces'][1:]
        if any(r.id not in blobs for r in others):
            continue
        count, scores = _compare(np.stack([np.frombuffer(blobs[r.id], '<f4') for r in others]))
        group['low'] = count
        if detailed:
            group['disagreements'] = {r.id: n for r, n in zip(others, scores)}
        with _LOCK:
            _COUNTS[cache_key] = count
            while len(_COUNTS) > 32768:
                _COUNTS.popitem(last=False)


def annotate(conn, mode, groups, *, detailed=False):
    """Attach decisions and consistency counts. Return whether any scores are unavailable."""
    decisions = {key: (sig, decision) for key, sig, decision in conn.exec_driver_sql(
        'SELECT cluster,membership,decision FROM face_reviews WHERE mode=?', (mode,))}
    todo = []
    for group in groups:
        signature = membership(group)
        n = max(0, len(group['faces']) - 1)
        group.update(signature=signature, pairs=n*(n-1)//2, low=None, disagreements={})
        if n < 2:
            continue
        cache_key = (conn.engine.url.database, mode, group['id'], signature)
        with _LOCK:
            group['low'] = _COUNTS.get(cache_key)
        if detailed or group['low'] is None:
            todo.append((cache_key, group))
    if todo:
        try:
            # Bound the number of 2 KiB vectors fetched at once on a cold start.
            batch, size = [], 0
            for entry in todo:
                batch.append(entry)
                size += len(entry[1]['faces']) - 1
                if size >= 4096:
                    _measure(conn, batch, detailed)
                    batch, size = [], 0
            if batch:
                _measure(conn, batch, detailed)
        except ModuleNotFoundError as exc:
            if exc.name != 'numpy':
                raise
    for group in groups:
        previous, decision = decisions.get(group['id'], (None, None))
        group['flagged'] = (group['low'] or 0) * 5 > group['pairs']
        group['changed'] = bool(previous and previous != group['signature'])
        group['reviewed'] = decision == 'reviewed' and not group['changed']
        group['pending'] = bool(group['faces'] and not group['reviewed'] and
                                (group['flagged'] or group['changed'] or decision == 'pending'))
    return any(g['pairs'] and g['low'] is None for g in groups)
