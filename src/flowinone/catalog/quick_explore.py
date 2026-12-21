"""Counts and links for Navigator's single-choice filter rows."""
from __future__ import annotations

from hashlib import sha256
import json
import re
from dataclasses import replace

from sqlalchemy import text

from .aliases import AliasMap, normalized, person_sql, tag_display_sql
from .classification import filter_sql
from .query import CatalogQuery
from .site_domains import SITE_DOMAIN_SQL

ROWS = (('tags', '標籤'), ('people', '人物'), ('country', '作品地區'), ('site_domain', '原始網站'))
VISIBLE_CHOICES = 6
CHOICE_PLACEHOLDER = 'quick-explore-choice-placeholder'
TECHNICAL_TAG = re.compile(r'^(?:(?:site|source|sync|status|parser|import|file|media)[:-]|https?://)', re.I)


def is_explore_tag(label):
    return bool(label and len(label) <= 160 and ',' not in label and not TECHNICAL_TAG.match(label))


def topic_queries(query, facets):
    item_count = sum(facets["types"].values())
    candidates = [tag for tag in facets["tags"] if tag["count"] < item_count * 0.9]
    pool = candidates or facets["tags"]
    if query.sort == 'daily':
        pool = sorted(pool, key=lambda tag: sha256(f"{query.seed}:{tag['name']}".encode()).digest())
    for tag in pool[:6]:
        yield tag, CatalogQuery.create(**{
            **query.public_dict(), "tags": (tag["name"],), "tag_mode": "any", "cursor": "", "target": "",
        })


def _channel_value_sources(subjects):
    # Probe only the selected items and their adjacent albums/members.
    return f'''SELECT s.id AS item_id,s.id AS owner_id FROM {subjects} s
        UNION SELECT s.id,m.member_id FROM {subjects} s
            CROSS JOIN catalog_album_members m ON m.album_id=s.id
        UNION SELECT s.id,m.album_id FROM {subjects} s
            CROSS JOIN catalog_album_members m ON m.member_id=s.id'''


def _field_candidates(field, field_binding):
    value = person_sql('j.value') if field == 'people' else 'j.value'
    return f'''SELECT DISTINCT s.item_id,{value} AS choice FROM value_sources s
        CROSS JOIN catalog_field_values f ON f.field_key={field_binding} AND f.catalog_item_id=s.owner_id
        CROSS JOIN json_each(f.values_json) j WHERE j.type='text' '''


def video_choice_aggregates(fields):
    """Build Quick Explore counts over the exact video facet set named selected."""
    ctes, selections, bindings = [], [], {}
    attributes = [field for field in ('people', 'country') if field in fields]
    if attributes:
        ctes.append(f"value_sources AS MATERIALIZED ({_channel_value_sources('selected')})")
    for field in attributes:
        field_binding = ':' + field + '_field'
        ctes.append(f'{field}_candidates AS ({_field_candidates(field, field_binding)})')
        predicate, _ = filter_sql((), choice=(field, 'candidate.choice'), item='candidate.item_id')
        # There is one bound field key per choice predicate.
        predicate = predicate.replace(':classification_choice_key', field_binding)
        bindings[field_binding[1:]] = field
        selections.append(f"""SELECT 'explore_{field}',candidate.choice,COUNT(*) FROM {field}_candidates candidate
            WHERE candidate.choice<>'' AND {predicate} GROUP BY candidate.choice""")
    if 'site_domain' in fields:
        # A video scope cannot contain an album that inherits its members' site.
        ctes.append(f"""video_domains AS MATERIALIZED (
            SELECT {SITE_DOMAIN_SQL} AS choice FROM selected s
            CROSS JOIN catalog_items i ON i.id=s.id WHERE i.original_url<>''
        )""")
        selections.append("SELECT 'explore_site_domain',choice,COUNT(*) FROM video_domains WHERE choice<>'' GROUP BY choice")
    return ctes, selections, bindings


def count_choices(service, query, field):
    """Count the results of replacing one row while keeping every other filter."""
    return count_choice_fields(service, query, (field,))[field]


def count_choice_fields(service, query, fields):
    """Share the same visible items and parent albums across choice rows."""
    eagle_allowed = service._eagle_allowed()
    parent_query = service._album_collapse_scope(query, browse_results=True, eagle_allowed=eagle_allowed)
    scope_sql, bindings = service.membership_query(replace(query, presentation=''))
    ctes = [f'scope AS MATERIALIZED ({scope_sql})']
    if parent_query is not None:
        parent_sql, parent_bindings = service.membership_query(parent_query)
        parent_sql = re.sub(r':([a-zA-Z_]\w*)', r':parent_\1', parent_sql)
        bindings.update({'parent_' + key: value for key, value in parent_bindings.items()})
        ctes.extend([f'parents AS MATERIALIZED ({parent_sql})',
                     '''subjects AS MATERIALIZED (
                         SELECT id FROM scope UNION SELECT id FROM parents
                     )'''])
    else:
        ctes.append('subjects AS (SELECT id FROM scope)')

    results = {field: [] for field in fields}
    queries = []
    with service.database.engine.connect() as conn:
        for field in fields:
            if field in {'people', 'country'} and not conn.execute(text('''SELECT 1 FROM catalog_field_values
                    WHERE field_key=:field LIMIT 1'''), {'field': field}).scalar():
                continue
            album_domains = (service.eagle_album_site_domains(parent_query or query, eagle_allowed=eagle_allowed)
                             if field == 'site_domain' else {})
            if field == 'site_domain' and not album_domains and not conn.execute(text('''
                    SELECT 1 FROM catalog_items WHERE original_url <> '' AND is_deleted=0 LIMIT 1
                    ''')).scalar():
                continue
            selection, params = _choice_sql(query, field, album_domains, collapse=parent_query is not None)
            queries.append(selection)
            bindings.update(params)
        if queries:
            aliases = AliasMap(conn) if 'people' in fields else None
            sql = f"WITH {', '.join(ctes)} " + ' UNION ALL '.join(queries) + ' ORDER BY field, count DESC, label'
            for field, label, count in conn.execute(text(sql), bindings):
                if not label or (field == 'tags' and not is_explore_tag(label)):
                    continue
                if field == 'people':
                    label = aliases.canonical('people', label)
                results[field].append((label, count))
    return {field: tuple(choices) for field, choices in results.items()}


def _choice_sql(query, field, album_domains, *, collapse):
    ctes, bindings = [], {}
    field_key = f':explore_{field}_field'
    if field == 'tags':
        label = tag_display_sql('t.name')
        ctes.extend([f'''tag_labels AS MATERIALIZED (
            SELECT t.id, {label} AS label FROM catalog_tags t)''',
            '''tag_choices AS MATERIALIZED (
            SELECT id, label, flowinone_label(label) AS choice FROM tag_labels)''',
            '''matches AS MATERIALIZED (
            SELECT s.id AS item_id, t.choice, MIN(t.label) AS label
            FROM subjects s JOIN catalog_item_tags it ON it.catalog_item_id=s.id
            JOIN tag_choices t ON t.id=it.tag_id GROUP BY s.id, t.choice)'''])
    elif field == 'site_domain':
        bindings['album_site_domains'] = json.dumps(album_domains)
        ctes.extend(['''album_sites AS MATERIALIZED (SELECT key AS item_id, value AS domain
            FROM json_each(:album_site_domains))''',
            f'''site_domains AS MATERIALIZED (
            SELECT s.id AS item_id, COALESCE(NULLIF({SITE_DOMAIN_SQL}, ''), a.domain) AS choice
            FROM subjects s JOIN catalog_items i ON i.id=s.id LEFT JOIN album_sites a ON a.item_id=s.id)''',
            '''matches AS (
            SELECT item_id, choice, choice AS label FROM site_domains WHERE choice<>'')'''])
    else:
        if query.channel:
            ctes.append(f"value_sources AS ({_channel_value_sources('subjects')})")
            ctes.append(f"candidates AS ({_field_candidates(field, field_key)})")
        else:
            # For the full catalog, expand each field owner once before joining
            # to the subject set. An album's values may apply to many members.
            value = person_sql('j.value') if field == 'people' else 'j.value'
            ctes.append(f'''raw_values AS MATERIALIZED (
                SELECT DISTINCT f.catalog_item_id, {value} AS choice
                FROM catalog_field_values f, json_each(f.values_json) j
                WHERE f.field_key={field_key} AND j.type='text')''')
            ctes.append('''candidates AS (
                SELECT s.id AS item_id, r.choice FROM raw_values r JOIN subjects s ON s.id=r.catalog_item_id
                UNION SELECT s.id, r.choice FROM raw_values r
                    JOIN catalog_album_members m ON m.member_id=r.catalog_item_id JOIN subjects s ON s.id=m.album_id
                UNION SELECT s.id, r.choice FROM raw_values r
                    JOIN catalog_album_members m ON m.album_id=r.catalog_item_id JOIN subjects s ON s.id=m.member_id)''')
        # In member scope all applicable attributes must be tested against the
        # same member, even if the album passed the other attributes by itself.
        other_attributes = query.attribute if query.attribute_scope == 'members' else ()
        predicate, params = filter_sql(other_attributes, query.attribute_scope, query.country_mode,
                                       choice=(field, 'candidate.choice'), item='candidate.item_id')
        predicate = predicate.replace(':classification_choice_key', field_key)
        params.pop('classification_choice_key')
        bindings.update(params)
        bindings[field_key[1:]] = field
        ctes.append(f'''matches AS MATERIALIZED (
            SELECT candidate.item_id, candidate.choice, candidate.choice AS label
            FROM candidates candidate WHERE {predicate})''')

    visible = ''
    if collapse:
        # Index the matching albums, not every matching item and choice pair.
        ctes.append('''parent_matches AS MATERIALIZED (
            SELECT c.item_id, c.choice FROM matches c
            CROSS JOIN parents a ON a.id=c.item_id
        )''')
        visible = '''WHERE NOT EXISTS (
            SELECT 1 FROM catalog_album_members m
            CROSS JOIN parent_matches parent ON parent.item_id=m.album_id AND parent.choice=c.choice
            WHERE m.member_id=c.item_id)'''
    return f'''SELECT * FROM (WITH {', '.join(ctes)}
        SELECT '{field}' AS field, MIN(c.label) AS label, COUNT(*) AS count FROM matches c
        JOIN scope s ON s.id=c.item_id {visible}
        GROUP BY c.choice)''', bindings


def _changes(query, field, value=None):
    if field == 'tags':
        return {'tags': (value,) if value else (), 'tag_mode': 'any'}
    if field == 'site_domain':
        return {'site_domain': value or ''}
    remaining = tuple(attr for attr in query.attribute if not attr.startswith(field + '='))
    changes = {'attribute': (*remaining, field + '=' + value) if value else remaining}
    if field == 'country':
        changes['country_mode'] = 'any'
    return changes


def choice_query(query, field):
    changes = _changes(query, field)
    if len(changes.get('attribute', ())) < 40:
        return replace(query, **changes, cursor='')
    return None


def build_rows(service, query, effective_query, total, url):
    """Use canonical Catalog URL filters for toggling, replacement and clearing."""
    with service.database.engine.connect() as conn:
        aliases = AliasMap(conn)
    choices_by_field = service.quick_explore_rows(effective_query)
    rows = []
    clear_query = query
    for field, label in ROWS:
        if field == 'tags':
            values = query.tags
        elif field == 'site_domain':
            values = (query.site_domain,) if query.site_domain else ()
        else:
            values = tuple(attr.partition('=')[2] for attr in query.attribute if attr.startswith(field + '='))
        selected = values[0] if len(values) == 1 else None
        if field not in choices_by_field:
            continue
        counts = choices_by_field[field]
        if field == 'country' and not selected and len(counts) < 2:
            continue
        if selected and field in {'tags', 'people'}:
            kind = 'tag' if field == 'tags' else field
            selected = aliases.canonical(kind, selected)
        key = normalized if field == 'tags' else str
        choices = list(counts)
        if query.channel == 'video' and field == 'tags':
            choices = [(name, count) for name, count in choices if normalized(name) != 'bookmarks bar']
        if (query.channel == 'video' or field == 'site_domain') and not selected and not choices:
            continue
        if selected:
            clear_query = replace(clear_query, **_changes(clear_query, field))
            active = next((choice for choice in choices if key(choice[0]) == key(selected)), None)
            if active and choices.index(active) >= VISIBLE_CHOICES:
                choices.remove(active)
                choices.insert(0, active)
            elif not active:
                choices.insert(0, (selected, total))
        visible = []
        for name, count in choices[:VISIBLE_CHOICES]:
            active = bool(selected and key(name) == key(selected))
            visible.append({'label': name, 'count': count, 'active': active,
                            'url': url(**_changes(query, field, None if active else name))})
        more = choices[VISIBLE_CHOICES:]
        rows.append({'key': field, 'label': label, 'choices': visible, 'more': more,
                     'more_url': url(**_changes(query, field, CHOICE_PLACEHOLDER)) if more else ''})
    clear_url = url(tags=clear_query.tags, tag_mode=clear_query.tag_mode,
                    attribute=clear_query.attribute, country_mode=clear_query.country_mode,
                    site_domain=clear_query.site_domain) if clear_query != query else ''
    return (rows, clear_url) if any(row['choices'] for row in rows) else ([], '')
