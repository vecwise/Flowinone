"""Shared image controls use one exact Navigator scope and return destination."""

from urllib.parse import urlencode, urlsplit

from flask import url_for

from src.flowinone.catalog.query_params import query_pairs
from .detail_recommendations import browse_return, detail_query


def image_viewer_context(origin, item_id, parent):
    if not origin or origin[0] not in {'local', 'eagle'}:
        return None
    query = detail_query()
    return_to = browse_return()
    scoped = (item_id and return_to and urlsplit(return_to).path.rstrip('/') == '/navigator'
              and origin[0] in query.sources)
    params = urlencode(query_pairs(query))
    return {
        'item_id': item_id,
        'scope': query.signature(),
        'return_to': parent,
        'sequence_url': url_for('catalog.image_sequence') + '?' + params if scoped else '',
        'item_query': params,
    }
