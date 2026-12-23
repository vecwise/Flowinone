import json
from test_face_tuning import sample, angles
from src.flowinone.catalog import album_cache as cache


def fixture():
    return angles(sample(),[0,.3]*4)


def test_cache_roundtrip_add_edit_remove_and_invalidation():
    d = fixture()
    groups,entries,changed = cache.summaries(d,{})
    assert len(groups)==len(changed)==4
    loaded = []
    cached = json.loads(json.dumps(entries))
    restored,_,changed = cache.summaries(d,cached,loaded.append)
    assert not loaded and not changed
    assert restored['a'].faces==groups['a'].faces
    d.credits['b']={'new'}
    del d.albums['c']
    cached['a']['fingerprint']='old'
    assert cache.summaries(d,cached)[2]=={'a','b','c'}
    d.albums['d'].add('1')
    assert '1' not in cache.eligible(d,set()).albums['a']
