"""Compile Catalog keyword searches for browse results and Collection membership."""
from __future__ import annotations

from functools import lru_cache
import json
import re
from unicodedata import category

from .aliases import PEOPLE_FIELDS, AliasMap, normalized
from .classification import filter_sql
from .tag_rules import COUNTRY_ALIASES

_CHINESE = re.compile(r'[\u3400-\u9fff\U00020000-\U000323af]')
_QUERY_PART = re.compile(
    r'(?<!\S)(?P<field>tag|country|person):(?P<value>(?:"(?:[^"]|"")*"|[^\s"]+)(?=\s|$)|)'
    r'|"(?P<phrase>[^"]*)"|(?P<word>[^\s"]+)',
    re.IGNORECASE,
)
_WORD = re.compile(r'[^\W_]+')
_PREFIX_WORD = re.compile(r'[\w-]+')
_COUNTRIES = {name: names for names in COUNTRY_ALIASES.values() for name in names}
_CLASSIFICATION_FIELDS = (*PEOPLE_FIELDS, 'country', 'topics')
MATCH_NAMES = {'title': '標題', 'description': '描述', 'tags': '標籤',
                'people': '人物', 'country': '國家／地區', 'topics': '題材'}
_MATCH_ORDER = {field: index for index, field in enumerate(MATCH_NAMES)}


def search_terms(query):
    """Parse bare words, quoted phrases, and exact field values."""
    terms = []
    for match in _QUERY_PART.finditer(query.replace('\x00', ' ')):
        field, value, phrase, word = match.groups()
        if field:
            if value.startswith('"'):
                value = value[1:-1].replace('""', '"')
            value = value.strip()
            if not value:
                # An unfinished qualifier must not widen the search.
                return []
            terms.append((value, False, field.lower()))
            continue
        value = ' '.join((phrase if phrase is not None else word).split())
        if _WORD.search(value) or any(ord(char) > 127 and category(char).startswith('S') for char in value):
            terms.append((value, phrase is not None, ''))
    return terms


def _quoted(value):
    return '"' + value.replace('"', '""') + '"'


def _fts_part(value, phrase):
    if not _WORD.search(value):
        return ''
    if phrase:
        # Tags in the FTS document are concatenated. Check phrases against
        # individual tag values so two adjacent tags cannot form a phrase.
        return '{title description extracted_text} : ' + _quoted(value)
    return ' AND '.join(_quoted(word) + '*' for word in _PREFIX_WORD.findall(value) if _WORD.search(word))


@lru_cache(maxsize=512)
def _label_pattern(term):
    words = _WORD.findall(term)
    if not words:
        return None
    return re.compile(r'(?<![^\W_])' + r'[\W_]+'.join(map(re.escape, words)) + r'(?![^\W_])')


def label_matches(value, term):
    """Match a complete label, an adjacent word sequence, or a Chinese substring."""
    value = normalized(value)
    if value == term or (_CHINESE.search(term) and term in value):
        return True
    pattern = _label_pattern(term)
    return bool(pattern and pattern.search(value))


def _parts(keywords, aliases):
    spans = set(_COUNTRIES)
    spans.update(row[key] for row in aliases.rows for key in ('alias_normalized', 'canonical_normalized'))
    max_span = max(len(span.split()) for span in spans)
    parts = []

    def add(group, positions, total, value, phrase, field='', *, span=False):
        label = normalized(value)
        tags, people = aliases.variants('tag', label), aliases.variants('people', label)
        fts = ''
        if not field:
            text_values = set(tags + people) - {label}
            if not span:
                text_values.add(value)
            patterns = sorted({_fts_part(value, phrase) for value in text_values} - {''})
            fts = ' OR '.join('(' + pattern + ')' for pattern in patterns)
        parts.append({
            'group_id': group, 'positions': list(positions), 'total': total, 'label': label,
            'qualifier': field, 'value': value,
            'span': span, 'tags': tags, 'people': people, 'countries': _COUNTRIES.get(label, (label,)),
            'fts': fts, 'substring': value.lower() if not field and not span and _CHINESE.search(label) else '',
        })

    for group, keyword in enumerate(keywords):
        terms = search_terms(keyword)
        for start, (value, phrase, field) in enumerate(terms):
            add(group, [start], len(terms), value, phrase, field)
            if not phrase and not field:
                span = normalized(value)
                for end in range(start + 1, min(start + max_span, len(terms))):
                    next_label, next_phrase, next_field = terms[end]
                    if next_phrase or next_field:
                        break
                    span += ' ' + normalized(next_label)
                    if span in spans:
                        # A whole multiword alias can satisfy all its words,
                        # while all other words still have to match.
                        add(group, range(start, end + 1), len(terms), span, False, span=True)
    return parts


_SEARCH_PARTS = """search_parts AS MATERIALIZED (
    SELECT CAST(key AS INTEGER) AS part_id,
        json_extract(value, '$.group_id') AS group_id,
        json_extract(value, '$.positions') AS positions,
        json_extract(value, '$.total') AS total,
        json_extract(value, '$.label') AS label,
        json_extract(value, '$.qualifier') AS qualifier,
        json_extract(value, '$.value') AS value,
        json_extract(value, '$.span') AS span,
        json_extract(value, '$.tags') AS tags,
        json_extract(value, '$.people') AS people,
        json_extract(value, '$.countries') AS countries,
        json_extract(value, '$.fts') AS fts,
        json_extract(value, '$.substring') AS substring
    FROM json_each(:search_parts)
)"""


def _classification_hits(attribute_scope):
    clauses, params = [], {}
    for field in _CLASSIFICATION_FIELDS:
        predicate, _ = filter_sql((), choice=(field, 'hit.value'), item='hit.id')
        bind = f'search_field_{field}'
        if attribute_scope == 'members':
            member, _ = filter_sql((), scope='members', choice=(field, 'hit.value'), item='hit.id')
            # Only explicit qualifiers follow the selected classification scope.
            predicate = f"(CASE WHEN p.qualifier='' THEN {predicate} ELSE {member} END)"
        clauses.append(f'(hit.field_key=:{bind} AND {predicate.replace(":classification_choice_key", ":" + bind)})')
        params[bind] = field
    sql = """search_field_candidates AS MATERIALIZED (
        SELECT p.part_id, v.catalog_item_id AS id, v.field_key, j.value
        FROM catalog_field_values v
        CROSS JOIN json_each(v.values_json) j
        CROSS JOIN search_parts p
        WHERE v.field_key IN ('people', 'author', 'artist', 'country', 'topics') AND j.type='text'
        AND (v.source='user' OR NOT EXISTS (
            SELECT 1 FROM catalog_field_values manual WHERE manual.catalog_item_id=v.catalog_item_id
            AND manual.field_key=v.field_key AND manual.source='user'))
        AND CASE p.qualifier
            WHEN 'country' THEN v.field_key='country' AND j.value=p.value
            WHEN 'person' THEN v.field_key IN ('people','author','artist')
                AND flowinone_label(j.value) IN (SELECT value FROM json_each(p.people))
            WHEN '' THEN CASE
                WHEN v.field_key='country' THEN flowinone_label(j.value) IN (SELECT value FROM json_each(p.countries))
                    OR (NOT p.span AND flowinone_search_label(j.value,p.label))
                WHEN v.field_key='topics' THEN NOT p.span AND flowinone_search_label(j.value,p.label)
                ELSE flowinone_label(j.value) IN (SELECT value FROM json_each(p.people))
                    OR (NOT p.span AND flowinone_search_label(j.value,p.label))
            END
            ELSE 0
        END
    ), search_field_subjects AS (
        SELECT part_id, id, field_key, value FROM search_field_candidates
        UNION
        SELECT c.part_id, m.album_id, c.field_key, c.value FROM search_field_candidates c
        JOIN catalog_album_members m ON m.member_id=c.id
        UNION
        SELECT c.part_id, m.member_id, c.field_key, c.value FROM search_field_candidates c
        JOIN catalog_album_members m ON m.album_id=c.id
    ), search_field_hits AS (
        SELECT hit.part_id, hit.id,
            CASE WHEN hit.field_key IN ('author','artist') THEN 'people' ELSE hit.field_key END AS field,
            hit.value AS excerpt
        FROM search_field_subjects hit JOIN search_parts p ON p.part_id=hit.part_id
        WHERE """ + ' OR '.join(clauses) + ')'
    return sql, params


_TAG_HITS = """SELECT p.part_id, it.catalog_item_id AS id, 'tags' AS field, t.name AS excerpt
    FROM catalog_tags t CROSS JOIN search_parts p
    CROSS JOIN catalog_item_tags it ON it.tag_id=t.id
    WHERE p.qualifier IN ('','tag')
    AND (t.normalized_name IN (SELECT value FROM json_each(p.tags))
        OR (p.qualifier='' AND NOT p.span AND flowinone_search_label(t.normalized_name,p.label)))"""

_PEOPLE_HITS = """SELECT p.part_id, ip.catalog_item_id AS id, 'people' AS field, person.display_name AS excerpt
    FROM people person CROSS JOIN search_parts p
    CROSS JOIN item_people ip ON ip.person_id=person.id
    WHERE p.qualifier IN ('','person')
    AND (flowinone_label(person.display_name) IN (SELECT value FROM json_each(p.people))
        OR (p.qualifier='' AND NOT p.span AND flowinone_search_label(person.display_name,p.label)))"""

_SUBSTRING_HITS = """SELECT p.part_id, i.id,
        CASE WHEN instr(lower(i.title),p.substring)>0 THEN 'title' ELSE 'description' END AS field,
        CASE WHEN instr(lower(i.title),p.substring)>0 THEN i.title ELSE substr(i.description,1,360) END AS excerpt
    FROM catalog_items i CROSS JOIN search_parts p
    WHERE p.substring!='' AND (instr(lower(i.title),p.substring)>0 OR instr(lower(i.description),p.substring)>0)"""

_TEXT_HITS = """SELECT p.part_id, f.catalog_item_id AS id, NULL AS field, NULL AS excerpt
    FROM search_parts p CROSS JOIN catalog_fts f ON catalog_fts MATCH p.fts
    WHERE p.fts!=''"""

_MATCH_FIELDS = ' '.join(f"WHEN '{key}' THEN '{order}'" for key, order in _MATCH_ORDER.items())
_RANK_CTES = """search_rank_rows AS MATERIALIZED (
    SELECT rowid, catalog_item_id AS id, bm25(catalog_fts) AS rank,
        highlight(catalog_fts,1,char(1),char(2)) AS title,
        highlight(catalog_fts,2,char(1),char(2)) AS description,
        highlight(catalog_fts,3,char(1),char(2)) AS tags,
        snippet(catalog_fts,4,char(1),char(2),'…',20) AS content
    FROM catalog_fts WHERE catalog_fts MATCH :search_rank_query
    AND catalog_item_id IN (SELECT id FROM search_ids)
), search_rank AS (
    SELECT id, rank, title, description, tags, content, max(rowid)
    FROM search_rank_rows GROUP BY id
)"""


def compile_search(database, keywords, *, details=False, attribute_scope='effective'):
    """Return SQL CTEs that expose one search_ids row per qualifying item.

    Each hit covers one or more positions within a keyword line. All positions
    of a line are required, and any complete line can qualify the item.
    """
    with database.engine.connect() as conn:
        aliases = AliasMap(conn)
    parts = _parts(keywords, aliases)
    if not parts:
        return '', {}
    fields, params = _classification_hits(attribute_scope)
    params['search_parts'] = json.dumps(parts, ensure_ascii=False)
    hits = [_TEXT_HITS, _TAG_HITS, _PEOPLE_HITS, 'SELECT * FROM search_field_hits']
    if any(part['substring'] for part in parts):
        hits.append(_SUBSTRING_HITS)
    reason = f", MIN(CASE field {_MATCH_FIELDS} END || char(31) || field || char(31) || excerpt) AS reason" if details else ''
    ctes = [
        _SEARCH_PARTS,
        fields,
        'search_hits AS (' + ' UNION ALL '.join(hits) + ')',
        f"""search_complete_lines AS (
            SELECT hit.id, p.group_id {reason}
            FROM search_hits hit JOIN search_parts p ON p.part_id=hit.part_id
            CROSS JOIN json_each(p.positions) position
            GROUP BY hit.id, p.group_id HAVING COUNT(DISTINCT position.value)=MAX(p.total)
        )""",
        'search_ids AS MATERIALIZED (SELECT id' + (', MIN(reason) AS reason' if details else '')
        + ' FROM search_complete_lines GROUP BY id)',
    ]
    if details:
        rank_patterns = dict.fromkeys(part['fts'] for part in parts if part['fts'])
        params['search_rank_query'] = ' OR '.join('(' + pattern + ')' for pattern in rank_patterns) or '""'
        ctes.append(_RANK_CTES)
    return 'WITH ' + ', '.join(ctes), params
