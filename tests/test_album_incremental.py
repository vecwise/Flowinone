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


from src.flowinone.catalog import album_incremental as inc, album_linkage as linkage


def test_delta_matches_full_edges_without_moving_old_members():
    d = fixture()
    d.old.update({f:None for f in '345678'})
    groups,_,_ = cache.summaries(d,{})
    edges = linkage.evidence(d,groups,8,changed={'b','c','d'})
    assert edges==linkage.evidence(d,groups,8)
    result,review = inc.assign(d,groups,edges)
    assert set(result)==set('345678') and result['3']=='base'
    assert result['5']!=result['7']!='base' and 'c' in review
    assert set(linkage.evidence(d,groups,8,changed={'d'}))=={('a','d'),('b','d'),('c','d')}


def test_no_bridge_between_competing_anchors():
    d = fixture()
    d.credits.clear()
    d.old.update({'3':'other','4':'other','5':None,'6':None})
    groups,_,_=cache.summaries(d,{})
    result,review=inc.assign(d,groups,linkage.evidence(d,groups))
    assert result['5'] not in ('base','other') and review==['c']


def test_lock_and_confirmed_require_independent_strong_support():
    d = fixture()
    d.old.update({'3':None,'4':None})
    d.albums = {k:d.albums[k] for k in 'ab'}
    g,_,_=cache.summaries(d,{})
    for cut,blocked,target,joins in [(.70,set(),'a',False),(.85,{'base'},'a',False),
                                    (.85,set(),'c',False),(.85,set(),'a',True)]:
        m,_ = inc.assign(d,g,{('a','b'):(cut,cut-.05,.3)},blocked=blocked,confirmed={'base':target})
        assert (m['3']=='base')==joins


def test_person_rejection_overrides_visual_match():
    d=fixture()
    del d.credits['b']
    d.albums={a:d.albums[a] for a in 'ab'}
    d.old.update({'3':None,'4':None})
    groups,_,_=cache.summaries(d,{})
    result,review=inc.assign(d,groups,linkage.evidence(d,groups),rejected={('b','a')})
    assert result['3']!='base' and review==['b']


def test_replay_preserves_initial_and_protected_faces():
    from src.flowinone.catalog import album_replay,album_policy
    d=fixture()
    d.old['1']='pinned'
    baseline=d.old.copy()
    full,_=album_policy.project(d,*album_policy.prepare(d,{'pinned'}))
    for seed in range(5):
        m,stats,added=album_replay.replay(d,{'pinned'},{'pinned'},{},seed=seed)
        assert m['1']=='pinned' and d.old==baseline
        assert len(stats)==4 and len(added)==1
        assert len(album_replay.compare(d,full,m,added)['scores'])==2


def test_duplicate_views_never_cross_album_or_lock():
    d=angles(sample(),[0]*8)
    d.old.update({'2':None,'3':None,'4':None})
    members={}
    inc.duplicates(d,{'a','b'},members,{'base'},{})
    assert set(members)=={'3','4'} and members['3']==members['4']!='base'
    inc.duplicates(d,{'a'},members,set(),{})
    assert members['2']=='base'


def test_strong_signed_neighbor_beats_unsigned_lookalike():
    d=fixture()
    d.old.update({'3':None,'4':None,'5':'other','6':'other'})
    d.albums.pop('d')
    del d.credits['c']
    groups,_,_=cache.summaries(d,{})
    result,review=inc.assign(d,groups,{('a','b'):(.78,.70,.6),('b','c'):(.82,.7,.6)})
    assert result['3']=='base' and not review
