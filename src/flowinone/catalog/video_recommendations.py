"""Rank explainable video matches within the current Navigator scope."""

from collections import defaultdict
from dataclasses import replace
import json
import re

from sqlalchemy import text

from .aliases import AliasMap, normalized, tag_display_sql
from .classification import filter_sql
from .quick_explore import TECHNICAL_TAG
from .recommendation_tags import BASELINE, EXCLUDED_TAG_SOURCES, GENERIC_TAGS, TAG_QUALITY, WEIGHTED_TAGS, useful_tag
from .web_metrics import website_target

FIELD_REASONS = (('people', '同人物'), ('series', '同系列'), ('topics', '共同題材'))
GENERIC_WORDS = {'video', 'youtube', 'official', 'episode', 'part', 'watch', 'full', 'with', 'the', 'and', 'mp4'}
EPISODE_MARKER = re.compile(r'\s*(?:第\s*\d+\s*[集話话期]|\b(?:ep(?:isode)?\.?|part)\s*\d+\b)', re.I)


def _title_series(title):
    marker = EPISODE_MARKER.search(title)
    if marker and len(title[:marker.start()].strip(' -–—:：|【】[]')) >= 3:
        return normalized(title[:marker.start()].strip(' -–—:：|【】[]'))
    return ''


def _title_words(title):
    return {word for word in re.findall(r'[^\W_]{3,}', normalized(title))
            if not word.isdecimal() and word not in GENERIC_WORDS}


def _work_keys(item, origins):
    keys = set()
    for url in [item.get('original_url'), *(origin.get('original_url') for origin in origins.values())]:
        if target := website_target(url):
            keys.add(target[0])
    if 'local' in origins and item.get('content_fingerprint'):
        keys.add('file:' + item['content_fingerprint'])
    return keys


def related_videos(service, item, query, limit=4, *, offset=0, series_ids=(), ranking=WEIGHTED_TAGS):
    scope = replace(query, sort='recently_added', reverse=False, cursor='')
    scope_sql, bindings = service.membership_query(scope)
    fields = item['classification']['fields']
    matches = defaultdict(dict)
    pool_size = min(100, max(24, limit * 6))
    reserved_ids = tuple(dict.fromkeys((item['id'], *series_ids)))
    bindings.update(related_pool=pool_size, reserved_ids=json.dumps(reserved_ids))
    eligible = f'''WITH eligible AS MATERIALIZED (
        SELECT id FROM ({scope_sql}) WHERE id NOT IN (SELECT value FROM json_each(:reserved_ids))
    )'''
    from_scope = ' FROM eligible e JOIN catalog_items i ON i.id=e.id'
    ordered = " ORDER BY i.captured_at DESC, i.id LIMIT :related_pool"

    def collect(conn, key, label, predicate, params):
        for candidate in conn.execute(text(eligible + ' SELECT i.id' + from_scope + ' WHERE ' + predicate + ordered), {**bindings, **params}).scalars():
            matches[candidate].setdefault(key, label)

    with service.database.engine.connect() as conn:
        for key, label in FIELD_REASONS:
            field = fields.get(key, {})
            values = field.get('values', ())[:12]
            if not values or field.get('conflict'):
                continue
            predicate, params = filter_sql((), choice=(key, 'term.value'))
            collect(conn, key, label, f'EXISTS (SELECT 1 FROM json_each(:related_values) term WHERE {predicate})',
                    {**params, 'related_values': json.dumps(values, ensure_ascii=False)})

        series = _title_series(item['title'])
        if series:
            series_sql = (eligible + ' SELECT i.id, i.title' + from_scope + ' WHERE '
                          + "instr(ltrim(flowinone_label(i.title), ' -–—:：|【】[]'), :series)=1" + ordered)
            for row in conn.execute(text(series_sql), {**bindings, 'series': series}):
                if _title_series(row.title) == series:
                    matches[row.id].setdefault('series', '同系列')

        # Use tag provenance on both sides so imported folder labels cannot
        # dominate even when they happen to match manually named tags.
        aliases = AliasMap(conn)
        label = tag_display_sql('t.name')
        source_tags = conn.execute(text(f'''SELECT {label} AS label, MAX({TAG_QUALITY}) AS quality
            FROM catalog_item_tags it JOIN catalog_tags t ON t.id=it.tag_id
            WHERE it.catalog_item_id=:id AND it.source NOT IN {EXCLUDED_TAG_SOURCES}
            GROUP BY label'''), {'id': item['id']}).mappings()
        tags = {row['label']: row['quality'] for row in source_tags if
                (normalized(row['label']) not in GENERIC_TAGS and not TECHNICAL_TAG.match(row['label'])
                 if ranking == BASELINE else useful_tag(row['label']) and row['quality'] > 0)}
        if tags:
            variants = {variant: tag for tag in tags for variant in aliases.variants('tag', tag)}
            quality = '1.0' if ranking == BASELINE else f'MAX({TAG_QUALITY})'
            contribution = ('1.0 / f.total' if ranking == BASELINE else
                            'MIN(m.quality,m.anchor_quality) / (1.0 + 0.15*(f.total-1))')
            contribution_filter = '' if ranking == BASELINE else 'WHERE m.quality > 0'
            tag_sql = f'''{eligible}, selected AS MATERIALIZED (
                SELECT t.id AS tag_id,t.normalized_name,j.value AS label,a.value AS anchor_quality
                FROM json_each(:related_tags) j CROSS JOIN catalog_tags t ON t.normalized_name=j.key
                CROSS JOIN json_each(:anchor_tags) a ON a.key=j.value
            ), tag_matches AS MATERIALIZED (
                SELECT it.catalog_item_id AS id,t.label,t.anchor_quality,{quality} AS quality
                FROM selected t CROSS JOIN catalog_item_tags it ON it.tag_id=t.tag_id
                WHERE it.catalog_item_id IN (SELECT id FROM eligible) AND it.source NOT IN {EXCLUDED_TAG_SOURCES}
                GROUP BY it.catalog_item_id,t.label
            ), frequency AS (SELECT label, count(*) AS total FROM tag_matches GROUP BY label)
            SELECT m.id, sum({contribution}) AS score, group_concat(m.label,char(31)) AS labels
            FROM tag_matches m JOIN frequency f USING(label) JOIN catalog_items i ON i.id=m.id {contribution_filter}
            GROUP BY m.id
            ORDER BY score DESC, i.captured_at DESC, i.id LIMIT :related_pool'''
            for row in conn.execute(text(tag_sql), {**bindings, 'related_tags': json.dumps(variants),
                                                    'anchor_tags': json.dumps(tags)}):
                labels = '、'.join(sorted(row.labels.split(chr(31)))[:2])
                matches[row.id]['tags'] = (row.score, f'共同標籤：{labels}')

        words = _title_words(item['title'])
        if words:
            expression = 'title : (' + ' OR '.join(f'"{word}"' for word in sorted(words)[:12]) + ')'
            title_sql = f'''{eligible}
                SELECT i.id, i.title FROM catalog_fts
                CROSS JOIN catalog_fts_rowids ref ON ref.fts_rowid=catalog_fts.rowid
                CROSS JOIN catalog_items i ON i.id=ref.catalog_item_id
                WHERE catalog_fts MATCH :related_fts AND i.id IN (SELECT id FROM eligible)
                ORDER BY catalog_fts.rank, i.captured_at DESC, i.id LIMIT :related_pool'''
            for row in conn.execute(text(title_sql), {**bindings, 'related_fts': expression}):
                other = _title_words(row.title)
                overlap = len(words & other)
                if overlap:
                    matches[row.id]['title'] = overlap / len(words | other)

    # Fetch only bounded candidates. Keep explicit metadata ahead of topical
    # tags and title overlap, even when an imported work has many generic tags.
    def rank(signals):
        return ('people' in signals, 'series' in signals, 'topics' in signals,
                signals.get('tags', (0,))[0], signals.get('title', 0))

    ranked = sorted(matches, key=lambda key: rank(matches[key]), reverse=True)
    if not ranked:
        return []
    all_origins = service.get_origins_for_items([*reserved_ids, *ranked], folder=query.folder, archive=query.archive)
    seen = _work_keys(item, all_origins.get(item['id'], {}))
    if series_ids:
        with service.database.engine.connect() as conn:
            episodes = conn.execute(text('''SELECT id, original_url, content_fingerprint FROM catalog_items
                WHERE id IN (SELECT value FROM json_each(:reserved_ids))'''), bindings).mappings()
            for episode in episodes:
                seen.update(_work_keys(episode, all_origins.get(episode['id'], {})))
    results = []
    for start in range(0, len(ranked), pool_size):
        ids = ranked[start:start + pool_size]
        rows = service.list(replace(scope, limit=len(ids)), candidate_ids=tuple(ids), include_facets=False)['items']
        by_id = {row['id']: row for row in rows}
        for item_id in ids:
            candidate = by_id.get(item_id)
            if not candidate:
                continue
            keys = _work_keys(candidate, all_origins.get(item_id, {}))
            if seen.intersection(keys):
                seen.update(keys)
                continue
            seen.update(keys)
            # Skip earlier results only after deduplicating against them.
            if offset:
                offset -= 1
                continue
            signals = matches[item_id]
            reason = next((signals[key] for key, _ in FIELD_REASONS if key in signals),
                          signals.get('tags', (0, '標題相近'))[1])
            results.append({**candidate, 'recommendation_reason': reason})
            if len(results) == limit:
                return results
    return results
