from src.flowinone.catalog import face_tuning as t


def sample():
    albums = dict(a={'1','2'},b={'3','4'},c={'5','6'},d={'7','8'})
    photos = {p:p for pages in albums.values() for p in pages}
    return t.Sample(albums,dict(a={'a'},b={'a'},c={'c'},d={'d'}),photos,
                    {p:'base' for p in photos},{},{p:1 for p in photos})


def test_review_counts_independent_pairs_and_respects_aliases():
    s = sample()
    assert t.audit(s,s.old)['base']==dict(names=3,albums=4,pairs=5)
    s.albums['c'].add('1')
    assert t.audit(s,s.old)['base']['pairs']==4
    s.old['8']='tie'
    assert t.audit(s,s.old)['base']['pairs']==1
    s.credits['c']={'a'}
    assert not t.audit(s,s.old)
