from test_album_incremental import fixture
from src.flowinone.catalog import album_replay as replay


def test_pair_cohort_cannot_shrink_on_abstention():
    d=fixture()
    d.credits.clear()
    old=dict(d.old)
    old.update({'3':'new','4':'new'})
    result=replay.fixed_pairs(d,d.old,old,dict(d.old,**{'4':'tie'}),{'b'})
    assert result['unsigned']['positive']==result['all']['abstained']==3
    assert result['unsigned']['kept']==0
    assert replay.fixed_pairs(d,d.old,old,d.old,{'b'})['all']['recovered']==3


import pytest
from src.flowinone.catalog.album_guards import Guards


def test_manual_boundaries_and_unrelated_groups():
    d=fixture()
    d.old.update({'1':'locked','8':None})
    policy=Guards(frozenset({'locked'}),frozenset({('b','a')}))
    assert not policy.permits(d,'a','b') and not policy.permits(d,'b','a')
    proposal=dict(d.old,**{'8':'new','2':'auto'})
    assert policy.changes(d,proposal,{'2'})==([('2','base','auto')],{'8':'new'})
    for f,target in [('1','other'),('2','locked'),('8','locked'),('3','other')]:
        with pytest.raises(ValueError):
            policy.changes(d,{**proposal,f:target},{'1','2'})


from src.flowinone.catalog import album_cache as cache
from test_face_tuning import angles


def test_shared_pages_vote_once_and_conflicting_copies_abstain():
    d=fixture()
    d.albums['b']=set(d.albums['a'])
    local,aliases=cache.canonical(d,Guards())
    assert aliases['a']==['a','b'] and local.albums['a']=={'1','2'} and not local.albums['b']
    d.credits['b']={'other'}
    assert not cache.canonical(d,Guards())[0].albums['a']
    del d.credits['c']
    d.credits['5']=d.credits['6']={'x'}
    assert cache.canonical(d,Guards())[0].credits['c']=={'x'} and 'c' not in d.credits


def test_distinct_secondary_is_not_used_to_match_primary():
    d=angles(fixture(),[0,.22,.44,.66,.88,1.1,3.,3.3])
    d.albums={'a':set(d.faces)}
    groups,entries,_=cache.summaries(d,{},split=True)
    assert set(entries['a']['secondary'])=={'7','8'}
    assert not set(groups['a'].faces).intersection(entries['a']['secondary'])


from dataclasses import replace
from src.flowinone.catalog import album_local as local


def test_old_split_neighbors_reunite_without_moving_outsiders():
    d=angles(fixture(),[0,.25,0,.25,.1,.35,3.,3.3])
    d.credits.clear()
    d.old={str(i):str((i+1)//2) for i in range(1,9)}
    base=replace(d,albums={a:d.albums[a] for a in 'abd'})
    state=local.plan(base,Guards()).state
    # Simulate a previously fragmented automatic assignment.
    d.old['5']=d.old['6']=None
    p=local.plan(d,Guards(),state)
    assert p.affected==set('abc')
    assert p.result['1']==p.result['3']==p.result['5']
    assert p.result['7']==d.old['7']
    repeat=local.plan(replace(d,old=p.result),Guards(),p.state)
    assert not repeat.moves and not repeat.added and not repeat.affected


def test_incremental_and_full_respect_locked_and_rejected():
    d=fixture()
    d.old={str(i):str((i+1)//2) for i in range(1,9)}
    policy=Guards(frozenset({'4'}),frozenset({('b','a')}))
    p=local.plan(d,policy)
    assert p.result['1']!=p.result['3']
    assert p.result['8']=='4' and 'd' not in p.affected


def test_independent_views_still_count_when_one_page_is_shared():
    d=fixture()
    d.albums['a'].add('5')
    d.albums['b'].add('5')
    d.old={f:'previous-'+f for f in d.faces}
    p=local.plan(d,Guards())
    assert p.result['1']==p.result['3']!=p.result['5']
    assert p.result['1']!=p.result['7']
    assert p.state['pairs']


def test_competing_credits_cannot_join_via_unsigned_or_frozen_views():
    d=fixture()
    d.credits.pop('b')
    d.old={f:'previous-'+f for f in d.faces}
    p=local.plan(d,Guards(frozenset({'previous-7','previous-8'})))
    assert p.result['1']!=p.result['5'] and p.result['7']=='previous-7'
    assert any('d' in {a for a,f in pair} for pair in p.state['pairs'])


def test_second_subject_routes_to_review_and_never_votes_as_primary():
    d=angles(fixture(),[0,.22,.44,.66,.88,1.1,3.,3.3])
    d.albums={'a':set(d.faces)}
    d.old=dict.fromkeys(d.faces)
    p=local.plan(d,Guards())
    assert p.result['1']!=p.result['7']==p.result['8']
    assert len(p.state['secondary'])==1


def test_manual_lock_refreshes_only_affected_cache():
    d=angles(fixture(),[0,.25,.1,.35,.1,.35,3.,3.3])
    d.old={f:'old-'+f for f in d.faces}
    base=local.plan(d,Guards())
    revised=replace(d,old=base.result)
    locked=Guards(frozenset({base.result['7']}))
    delta=local.plan(revised,locked,base.state)
    assert delta.state['changed']==1 and 'a' not in delta.affected
    assert delta.result==base.result


def test_rejected_target_applies_to_all_identical_copies():
    d=fixture()
    d.albums['b']=d.albums['a']
    d.credits['c']={'a'}
    d.old={f:'group-'+f for f in d.faces}
    p=local.plan(d,Guards(rejected=frozenset({('b','a')})))
    assert p.result['1']!=p.result['5']
