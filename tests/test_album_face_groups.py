"""Exercise independent photo evidence and offline Catalog publication."""

from dataclasses import replace
from math import cos, radians, sin

import pytest
from sqlalchemy import text

from src.flowinone.catalog.album_face_groups import group_profiles, refresh_album_face_groups
from src.flowinone.catalog.album_face_scan import Profile


def make_profile(angle, fingerprints):
    np = pytest.importorskip('numpy')
    unit = np.array([cos(radians(angle)), sin(radians(angle))], dtype=np.float32)
    fingerprints = tuple(fingerprints)
    return Profile(3, 3, 3, 0, 'ready', fingerprints, tuple((key, unit) for key in fingerprints))


def test_grouping_requires_independent_matches_for_every_album_pair():
    pytest.importorskip('scipy')
    first = make_profile(0, 'abc')
    middle = make_profile(40, 'def')
    last = make_profile(95, 'ghi')
    duplicate = make_profile(0, 'abj')
    grouped = group_profiles({'first': first, 'middle': middle, 'last': last})
    assert set(grouped) == {'first', 'middle'}
    assert grouped['first'] == grouped['middle']
    assert not group_profiles({'first': first, 'duplicate': duplicate})


def test_refresh_publishes_all_outcomes_and_discards_checkpoint(tmp_path, monkeypatch):
    from src.flowinone.resource_library.database import ResourceDatabase

    pytest.importorskip('filelock')
    pytest.importorskip('scipy')
    db = ResourceDatabase(tmp_path / 'flowinone.sqlite3')
    with db.write_transaction() as conn:
        conn.execute(text("""INSERT INTO catalog_items (id,identity_key,item_type,title,indexed_at)
            VALUES ('a','a','album','a','2026-12-07'),('b','b','album','b','2026-12-07'),
                   ('none','none','album','none','2026-12-07')"""))
    images = tmp_path / 'Eagle.library' / 'images'
    images.mkdir(parents=True)
    initial = ('1' * 64, images, dict.fromkeys(('a', 'b', 'none'), []))
    monkeypatch.setattr('src.flowinone.catalog.album_face_groups.snapshot', lambda *_: initial)

    def collect(*args, checkpoint, **kwargs):
        checkpoint.write_text('checkpoint')
        return {'a': replace(make_profile(0, 'abc'), portrait=('photo', 80., 35., 25., 3.)),
                'b': make_profile(0, 'def'),
                'none': Profile(3, 0, 0, 1, 'no_face', (), ())}

    monkeypatch.setattr('src.flowinone.catalog.album_face_groups.collect', collect)
    result = refresh_album_face_groups(db, tmp_path, 10, 4, lambda *_: None)
    assert result == {'albums': 3, 'groups': 1, 'photos': 9, 'errors': 1,
                      'status': {'grouped': 2, 'no_face': 1}}
    with db.engine.connect() as conn:
        assert conn.exec_driver_sql('SELECT * FROM album_face_crops').all() == [('a','photo',80.,35.,25.,3.)]
        rows = conn.execute(text('SELECT album_id,status,group_id FROM catalog_album_face_profiles ORDER BY album_id')).all()
    assert rows[0].group_id and rows[0].group_id == rows[1].group_id
    assert rows[2] == ('none', 'no_face', None)
    assert not list((tmp_path / 'album-face-work').glob('*.sqlite3'))
    assert list(images.iterdir()) == []


def test_shared_engine_and_catalog_profile_choose_independent_photos(tmp_path):
    np = pytest.importorskip('numpy')
    pytest.importorskip('scipy')
    from src.allinone_core.vision.buffalo import BuffaloFaceModels, Face
    from src.flowinone.catalog import album_face_model, album_face_scan, video_face_scan

    assert album_face_model.BuffaloFaceModels is video_face_scan.BuffaloFaceModels is BuffaloFaceModels

    class SyntheticModel:
        def analyze(self, ident, data):
            return [Face(ident, 80, np.array([1., 0.]), (35., 25., 3.))]

    photos = []
    for ident in 'ABCDEFG':
        directory = tmp_path / (ident + '.info')
        directory.mkdir()
        (directory / 'fixture.jpg').write_bytes(b'A' if ident == 'G' else ident.encode())
        photos.append((ident, 'jpg', 0))
    solo = album_face_scan._profile(tmp_path, photos[:1], SyntheticModel())
    assert not solo.representatives
    assert solo.portrait == ("A", 80., 35., 25., 3.)
    profile = album_face_scan._profile(tmp_path, photos, SyntheticModel())
    assert profile.status == 'ready'
    assert profile.portrait[1:] == (80., 35., 25., 3.)
    assert album_face_scan._load_profile(album_face_scan._save_profile(profile)).portrait == profile.portrait
    assert profile.usable == profile.dominant == 6
    assert len({digest for digest, _ in profile.representatives}) == 5
