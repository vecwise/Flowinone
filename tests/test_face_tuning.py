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


from src.flowinone.catalog import album_consensus as ac


def angles(d,values):
    import numpy as np
    for i,x in enumerate(values,1):
        d.vectors[str(i)]=np.array([np.cos(x),np.sin(x)],dtype=np.float32)
    return d


def test_local_core_excludes_other_and_duplicate_only():
    d=angles(sample(),[0,.25,.5,.8,3.,3.,3.,3.])
    d.albums={'all':set(d.faces),'copies':{'5','6','7'}}
    assert set(ac.core(d,'all').faces)=={'1','2','3','4'}
    assert ac.core(d,'copies') is None
    assert len(ac.core(d,'all',limit=3).representatives)==3


def test_equal_costars_are_not_forced_together():
    d=angles(sample(),[0,.2,.4,.6,2.6,2.8,3.,3.2])
    d.albums={'all':set(d.faces)}
    assert ac.core(d,'all') is None


from src.flowinone.catalog import album_linkage as al


def test_linkage_rejects_bridges_and_one_matching_view():
    groups = dict.fromkeys('abc')
    edges = {('a','b'):(.9,.7,.6),('b','c'):(.87,.8,.7),('a','c'):(.8,.2,.1)}
    assert al.partition(groups,edges)==[['a','b'],['c']]
    assert al.partition(groups,edges,threshold=.75,support=3)==[['a'],['b','c']]


def test_masked_scores_ignore_names_and_shared_photos():
    d=angles(sample(),[0,.2,.05,.25,2.,2.2,2.05,2.25])
    cores=ac.cores(d)
    evidence=al.evidence(d,cores)
    assert al.masked_retrieval(d,cores,evidence)==dict(same=1,hits=1,different=5,cross=1)
    d.credits.clear()
    assert evidence==al.evidence(d,ac.cores(d))
    d.albums['b'].add('1')
    assert ('a','b') not in al.evidence(d,cores)


from src.flowinone.catalog import album_policy as policy


def test_unsigned_bridge_and_different_credits_stay_provisional():
    d = angles(sample(), [0,.3]*4)
    del d.credits['d']
    groups,edges = policy.prepare(d,set())
    result,review = policy.project(d,groups,edges)
    assert result['1']==result['4']!=result['5']
    assert ('a','c') in review
    assert result['7']==result['8']
    d.old = result
    assert policy.project(d,*policy.prepare(d,set()))[0]==result


def test_fixed_members_shared_pages_and_mixed_credits_are_untouched():
    d = angles(sample(), [0,.3]*4)
    d.old['1']='locked'
    d.credits['b'].add('c')
    d.credits['5']={'other'}
    d.albums['a'].add('8')
    assert not policy.prepare(d,{'locked'})[0]


def test_matching_names_still_require_two_visual_links():
    d = angles(sample(), [0,.3,3.,3.3,0,.3,0,.3])
    groups,edges = policy.prepare(d,set())
    result,_ = policy.project(d,groups,edges)
    assert result['1']!=result['3']
    d.old = result
    assert len(t.fragmented(d))==1
