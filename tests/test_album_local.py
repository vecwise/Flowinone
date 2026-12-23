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
