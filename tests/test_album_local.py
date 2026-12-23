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
