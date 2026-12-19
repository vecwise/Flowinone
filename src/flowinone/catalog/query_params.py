"""Shared transport conversion for Catalog queries; independent of Flask."""
from dataclasses import fields

from .query import CATALOG_SOURCES, CatalogQuery


def query_from_params(params, *, scopes=("all", "gallery", "resources"), restrict_sources=True, legacy_bookmark=True):
    """Accept URL MultiDicts or validated API mappings without losing list values.

    HTTP boundaries retain their own strictness and response format. Legacy HTML
    scopes constrain source defaults; API scopes remain independent predicates.
    """
    def many(key):
        if hasattr(params, 'getlist'):
            return params.getlist(key)
        value = params.get(key)
        return value if isinstance(value, (list, tuple)) else [value] if value is not None else []

    values = {field.name: params[field.name] for field in fields(CatalogQuery) if field.name in params}
    scope = str(params.get('scope') or 'all').strip().lower()
    scope = scope if scope in scopes else 'all'
    allowed = CATALOG_SOURCES[:-1] if restrict_sources and scope == 'gallery' else CATALOG_SOURCES
    sources = many('source') if 'source' in params else many('sources')
    values.update(scope=scope, sources=tuple(s for s in sources if s in allowed) or allowed,
                  tags=many('tags'), attribute=many('attribute'),
                  item_type=params.get('type') or params.get('item_type'))
    if legacy_bookmark and values['item_type'] == 'bookmark':
        values.update(item_type='', sources=('bookmarks',))
    return CatalogQuery.create(**values)


def query_pairs(query: CatalogQuery, *, cursor=None, return_to=None):
    """Serialize canonical filters; presentation and return context stay external."""
    pairs = [("scope", query.scope)]
    if query.channel:
        pairs.append(('channel', query.channel))
    if query.album_reading:
        pairs.append(('album_reading', '1'))
    if query.presentation:
        pairs.append(('presentation', query.presentation))
    if query.mode:
        pairs.append(('mode', query.mode))
    if return_to:
        pairs.append(("return_to", return_to))
    if query.q:
        pairs.append(("q", query.q))
    pairs.extend(("source", source) for source in query.sources)
    if query.item_type:
        pairs.append(("type", query.item_type))
    if query.media:
        pairs.append(("media", query.media))
    if query.copy_status:
        pairs.append(('copy_status', query.copy_status))
    if query.site_domain:
        pairs.append(('site_domain', query.site_domain))
    if query.bookmark_group:
        pairs.append(('bookmark_group', query.bookmark_group))
    if query.folder:
        pairs.append(("folder", query.folder))
    if query.target:
        pairs.append(("target", query.target))
    if query.tags:
        pairs.extend((("tags", ",".join(query.tags)), ("tag_mode", query.tag_mode)))
    pairs.extend(('attribute', value) for value in query.attribute)
    if query.attribute or query.attribute_scope != 'effective':
        pairs.append(('attribute_scope', query.attribute_scope))
    if query.country_mode != 'any' or any(v.startswith('country=') for v in query.attribute):
        pairs.append(('country_mode', query.country_mode))
    if query.favorite:
        pairs.append(("favorite", "1"))
    if query.unviewed:
        pairs.append(("unviewed", "1"))
    if query.archive == "archived":
        pairs.append(("archive", "archived"))
    if query.duration_min is not None:
        pairs.append(("duration_min", str(query.duration_min)))
    if query.duration_max is not None:
        pairs.append(("duration_max", str(query.duration_max)))
    if query.added_from:
        pairs.append(("added_from", query.added_from))
    if query.added_to:
        pairs.append(("added_to", query.added_to))
    pairs.extend((("sort", query.sort), ("limit", str(query.limit))))
    if query.reverse:
        pairs.append(("reverse", "1"))
    if query.seed:
        pairs.append(("seed", str(query.seed)))
    if cursor:
        pairs.append(("cursor", cursor))
    return pairs
