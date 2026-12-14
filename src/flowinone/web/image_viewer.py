"""Eagle image viewing keeps an explicit Navigator scope and one return destination."""

from urllib.parse import urlencode, urlsplit

from flask import url_for

from src.flowinone.catalog.browse import CatalogService
from src.flowinone.catalog.query_params import query_pairs
from .database import request_database
from .detail_recommendations import browse_return, detail_query


def image_viewer_context(origin, kind):
    if not origin or origin[0] != 'eagle' or kind != 'image':
        return None
    query = detail_query()
    service = CatalogService(request_database())
    # Origin identity is indexed even when the owning list starts at a later cursor.
    from sqlalchemy import text
    with service.database.engine.connect() as conn:
        item_id = conn.execute(text("SELECT catalog_item_id FROM catalog_origins WHERE source_kind='eagle' AND source_key=:key AND stale=0 LIMIT 1"), {'key': origin[1]}).scalar()
    return_to = browse_return()
    scoped = return_to and urlsplit(return_to).path.rstrip('/') == '/navigator' and 'eagle' in query.sources
    params = urlencode(query_pairs(query))
    return {
        'item_id': item_id,
        'scope': query.signature(),
        'return_to': return_to or url_for('catalog.navigator_page'),
        'sequence_url': url_for('catalog.image_sequence') + '?' + params if scoped else '',
        'item_query': params,
    }
