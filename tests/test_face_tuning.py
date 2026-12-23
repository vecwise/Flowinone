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


from src.flowinone.catalog import face_benchmark as bench


def test_metrics_and_folds():
    d = sample()
    results = bench.evaluate(d,d.old)
    assert (results['same'],results['different_primary'],results['macro'])==(1,5,1)
    d.albums['c'].add('1')
    partition=bench.folds(d)
    assert partition['a']==partition['b']==partition['c']
    assert bench.evaluate(d,d.old)['different']==4
    assert bench.interval([.5,1])==bench.interval([.5,1])


def test_grid_never_rewards_abstention_or_false_links():
    def trial(x):
        return dict(decided=3 if x==1 else 4,different_primary=int(x==2),
                    different=5,macro=float(x),within=0,moved=x)
    (params,_),runs=bench.search([dict(x=i) for i in range(3)],trial)
    assert params['x']==0 and len(runs)==3
