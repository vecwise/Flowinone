"""Bounded suggestions drawn from the same visible Catalog scope as search."""

from dataclasses import replace

from sqlalchemy import text

from .aliases import PEOPLE_FIELDS, alias_display_sql, normalized
from .classification import filter_sql


def _classification_labels(fields, scope):
    bindings, matches = {}, []
    for field in fields:
        predicate, _ = filter_sql((), scope=scope, choice=(field, 'c.value'), item='c.id')
        name = 'suggestion_' + field
        bindings[name] = field
        predicate = predicate.replace(':classification_choice_key', ':' + name)
        matches.append(f"(c.field_key=:{name} AND {predicate})")
    keys = ', '.join(':' + name for name in bindings)
    sql = f"""classification_owners AS MATERIALIZED (
        SELECT id, id AS owner_id FROM visible
        UNION ALL SELECT s.id, m.member_id FROM visible s
            CROSS JOIN catalog_album_members m ON m.album_id=s.id
        UNION ALL SELECT s.id, m.album_id FROM visible s
            CROSS JOIN catalog_album_members m ON m.member_id=s.id
    ), classification_subjects AS (
        SELECT DISTINCT s.id, v.field_key, j.value FROM classification_owners s
        CROSS JOIN catalog_field_values v ON v.catalog_item_id=s.owner_id
        CROSS JOIN json_each(v.values_json) j
        WHERE v.field_key IN ({keys}) AND j.type='text'
    )"""
    labels = f"SELECT DISTINCT c.value AS label FROM classification_subjects c WHERE {' OR '.join(matches)}"
    return sql, labels, bindings


def suggestions(service, query, field, prefix):
    # The draft being edited is independent of the form's browsing scope.
    scope, params = service.membership_query(replace(query, q='', cursor=''))
    ctes = [f'visible AS MATERIALIZED ({scope})']
    if field == 'tag':
        raw = """SELECT DISTINCT t.name AS label FROM visible s
            CROSS JOIN catalog_item_tags it ON it.catalog_item_id=s.id
            CROSS JOIN catalog_tags t ON t.id=it.tag_id"""
    else:
        fields = PEOPLE_FIELDS if field == 'person' else ('country',)
        classification, raw, bindings = _classification_labels(fields, query.attribute_scope)
        ctes.append(classification)
        params.update(bindings)
        if field == 'person':
            raw += """ UNION SELECT p.display_name AS label FROM visible s
                CROSS JOIN item_people ip ON ip.catalog_item_id=s.id
                CROSS JOIN people p ON p.id=ip.person_id
                WHERE p.display_name IS NOT NULL"""
    ctes.append(f'raw_labels AS ({raw})')
    alias_kind = {'tag': 'tag', 'person': 'people'}.get(field)
    label = alias_display_sql(alias_kind, 'label') if alias_kind else 'label'
    ctes.append(f'labels AS MATERIALIZED (SELECT DISTINCT {label} AS label FROM raw_labels)')
    alias_match = """OR EXISTS (
        SELECT 1 FROM catalog_aliases a WHERE a.kind=:suggestion_alias_kind
        AND a.canonical_normalized=flowinone_label(label) AND instr(a.alias_normalized,:suggestion_prefix)>0
    )""" if alias_kind else ''
    params.update(suggestion_prefix=normalized(prefix), suggestion_alias_kind=alias_kind)
    sql = f"""WITH {', '.join(ctes)}
        SELECT label FROM labels
        WHERE length(trim(label))>0
        AND (:suggestion_prefix='' OR instr(flowinone_label(label),:suggestion_prefix)>0 {alias_match})
        ORDER BY instr(flowinone_label(label),:suggestion_prefix)=1 DESC, flowinone_label(label), label
        LIMIT 12"""
    with service.database.engine.connect() as conn:
        return list(conn.execute(text(sql), params).scalars())
