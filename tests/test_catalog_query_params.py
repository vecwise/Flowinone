"""Query transport round trips preserve membership and paging semantics."""
from urllib.parse import parse_qsl, urlencode

from werkzeug.datastructures import MultiDict

from src.flowinone.catalog.query import CatalogQuery
from src.flowinone.catalog.query_params import query_from_params, query_pairs


def test_full_query_round_trip():
    query = CatalogQuery.create(q='工作 design', mode='general', sources=['local', 'bookmarks'],
        tags=['design', '工作'], attribute=['country=日本', 'country=美國', 'censorship=無碼'],
        attribute_scope='members', country_mode='any', folder='Work / Design', copy_status='missing_eagle',
        favorite=True, unviewed=True, archive='archived', duration_min=0, duration_max=120,
        added_from='2026-01-01', added_to='2026-12-31', sort='random', seed=42,
        reverse=True, limit=24, cursor='next')
    args = MultiDict(parse_qsl(urlencode(query_pairs(query, cursor=query.cursor))))
    assert args['copy_status'] == 'missing_eagle'
    assert query_from_params(args) == query


def test_html_legacy_source_defaults_and_api_independent_scope():
    args = MultiDict([('scope', 'gallery'), ('source', 'resources')])
    assert query_from_params(args).sources == ('local', 'eagle', 'bookmarks')
    assert query_from_params(args, restrict_sources=False).sources == ('resources',)
    assert query_from_params(MultiDict([('type', 'bookmark')])).sources == ('bookmarks',)
    assert query_from_params({'type': 'bookmark'}, legacy_bookmark=False).item_type == 'bookmark'
