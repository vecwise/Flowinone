"""Consistency math and review decisions independent of the desktop fixture."""
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine

from src.flowinone.catalog.face_review import _compare, annotate, decide


def test_bounded_pairs_match_full_matrix():
    import numpy as np

    # More than two tiles, including a short last tile and exact .50 boundary.
    matrix = np.random.default_rng(13).normal(size=(535, 8)).astype('<f4')
    matrix /= np.linalg.norm(matrix, axis=1, keepdims=True)
    matrix[0] = 0
    matrix[0, 0] = 1
    matrix[1, 0] = .5
    low = matrix @ matrix.T < .5
    np.fill_diagonal(low, False)
    assert _compare(matrix) == (int(low.sum()//2), low.sum(axis=1).tolist())


def test_manual_review_threshold_and_mode_isolation():
    import numpy as np

    db = create_engine('sqlite://')
    with db.begin() as conn:
        conn.exec_driver_sql('CREATE TABLE face_observations(id TEXT PRIMARY KEY,embedding BLOB)')
        conn.exec_driver_sql('''CREATE TABLE face_reviews(mode,cluster,membership,decision,updated_at,
            PRIMARY KEY(mode,cluster))''')
        # Of five non-anchor faces, two disagree with the final face (2/10).
        vectors = [(1.,0.), (1.,0.), (1.,0.), (.6,.8), (.6,.8), (0.,1.)]
        conn.exec_driver_sql('INSERT INTO face_observations VALUES(?,?)',
            [(str(i),np.array(v,dtype='<f4').tobytes()) for i,v in enumerate(vectors)])
        group = dict(id='threshold',faces=[SimpleNamespace(id=str(i)) for i in range(6)])
        annotate(conn,'general',[group])
        assert group['low']==2 and group['pairs']==10 and not group['pending']
        decide(conn,'general',group,group['signature'],'pending')
        annotate(conn,'general',[group])
        assert group['pending'] and not group['reviewed']
        annotate(conn,'music',[group])
        assert not group['pending'] and not group['reviewed']
        with pytest.raises(ValueError):
            decide(conn,'general',group,'obsolete','reviewed')


def test_24_samples_use_available_video_when_container_has_a_long_tail(monkeypatch):
    from src.flowinone.catalog import person_portraits, video_face_scan
    import cv2
    import numpy as np

    jpeg = cv2.imencode('.jpg',np.zeros((16,16,3),np.uint8))[1].tobytes()
    seeks = []
    def decode(ffmpeg, path, start, filters):
        seeks.append(start)
        return SimpleNamespace(stdout=jpeg if start<20 else b'')

    monkeypatch.setattr(video_face_scan, '_original', lambda *_: 'sample.mp4')
    monkeypatch.setattr(video_face_scan, '_decode', decode)
    row = SimpleNamespace(item_type='video',source_key='Sample',duration_seconds=24,ext='mp4')
    output = list(person_portraits.timed_frames(None,row,'ffmpeg',samples=24))
    assert len(output)==len({s for s,_ in output})==24
    assert all(0 < s < 20 for s,_ in output)
    assert len(seeks)==len(set(seeks))==28
