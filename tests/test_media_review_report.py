"""Confirmation artifacts preserve titles/links without executing source markup."""
import pytest

from scripts.render_media_review import prepare_items, render_review


def item(**changes):
    return {'id':'catalog-a', 'title':'Original saved title',
            'original_url':'https://media.example/item?a=1&b=2',
            'reason':'The page mixes a player and images.', **changes}


def test_checklist_includes_titles_original_links_reasons_and_all_three_choices():
    row = item()
    result = render_review([row, row])
    assert '共 1 筆' in result
    assert 'Original saved title' in result
    assert '[開啟原站](<https://media.example/item?a=1&b=2>)' in result
    assert row['reason'] in result
    assert 'R001' in result
    assert '□ 影片　□ Album　□ 維持網頁' in result
    assert '不會自動修改' in result
    assert prepare_items([row])[0]['id'] == 'catalog-a'


def test_checklist_numbers_are_deterministic_and_source_markup_cannot_create_actions():
    one = item()
    two = {**one, 'id':'catalog-b', 'title':'<script>alert(1)</script> | [click](javascript:alert(1))\nNext',
           'original_url':'https://z.example/item', 'reason':'<img src=x onerror=alert(1)> | Unknown'}
    result = render_review([two, one])
    assert result == render_review([one, two])
    assert [(row['review_id'], row['id']) for row in prepare_items([two, one])] == [
        ('R001', 'catalog-a'), ('R002', 'catalog-b')]
    assert '<script>' not in result and '<img ' not in result
    assert '&lt;script&gt;' in result
    assert r'\| \[click\]' in result
    assert '<br>Next' in result


@pytest.mark.parametrize('url', ['javascript:alert(1)', 'file:///private/data',
                                  'https://user:password@media.example/item',
                                  'https://@media.example/item',
                                  'https://media.example/item\nInjected', 'https://[invalid'])
def test_invalid_or_credentialed_urls_do_not_become_clickable_links(url):
    row = {**item(), 'original_url':url}
    result = render_review([row])
    assert '[開啟原站]' not in result


def test_conflicting_duplicate_ids_and_missing_required_fields_fail_before_render():
    row = item()
    with pytest.raises(ValueError, match='conflicting'):
        render_review([row, {**row, 'reason':'Different evidence'}])
    with pytest.raises(ValueError, match='reason'):
        render_review([{**row, 'reason':''}])
    with pytest.raises(ValueError, match='JSON object'):
        render_review([None])
