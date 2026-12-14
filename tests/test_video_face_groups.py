"""Check track boundaries and both video face thresholds."""

from math import cos, radians, sin
from types import SimpleNamespace

import pytest


def _faces(np, key, angle, axes):
    vector = np.zeros(4, dtype=np.float32)
    vector[list(axes)] = [cos(radians(angle)), sin(radians(angle))]
    return tuple(axes_appearance(key, window, index, vector)
                 for window in range(2) for index in range(3))


def axes_appearance(key, window, index, vector):
    from src.flowinone.catalog.video_face_scan import Observation

    return Observation(key, window, index, 0, window*3 + index*.25, (10,10,70,70),
                       vector, 60., f'{key}-{window}-{index}')


def test_faces_are_tracked_within_shots_and_matched_at_two_thresholds():
    np = pytest.importorskip('numpy')
    pytest.importorskip('scipy')
    pytest.importorskip('cv2')
    from src.flowinone.catalog.video_face_groups import _match, _tracks
    from src.flowinone.catalog.video_face_scan import VideoScan

    data = {'a':_faces(np,'a',0,(0,1)), 'b':_faces(np,'b',30,(0,1)),
            'c':_faces(np,'c',0,(2,3)), 'd':_faces(np,'d',55,(2,3))}
    assert [len(t) for t in _tracks(data['a'])] == [3,3]
    videos = [SimpleNamespace(id=key,source_url='') for key in data]
    scans = {key:VideoScan(len(faces),faces) for key,faces in data.items()}
    results = _match(videos,scans)
    assert {key:tier for key,(tier,_) in results.items()} == {('a','b'):'strong', ('c','d'):'review'}
    for _, evidence in results.values():
        assert len(evidence) == 2
        assert evidence[0][1].window != evidence[1][1].window
        assert evidence[0][2].window != evidence[1][2].window


def test_identical_originals_count_once(tmp_path):
    pytest.importorskip('numpy')
    pytest.importorskip('scipy')
    pytest.importorskip('cv2')
    from src.flowinone.catalog.video_face_groups import _exact_duplicates

    videos = []
    for name, data in [('C',b'hello'),('A',b'hello'),('B',b'world')]:
        path = tmp_path / name
        path.write_bytes(data)
        videos.append(SimpleNamespace(id=name, key=name, size=len(data), path=path))
    assert _exact_duplicates(videos) == {'C'}


def test_work_aliases_are_not_independent_video_evidence():
    pytest.importorskip('numpy')
    pytest.importorskip('scipy')
    pytest.importorskip('cv2')
    from src.flowinone.catalog.video_face_groups import _source_key
    key = _source_key('https://youtu.be/abc12345678')
    assert key == _source_key('https://music.youtube.com/watch?v=abc12345678')
    assert key != _source_key('https://www.youtube.com/watch?v=abc12345679')
