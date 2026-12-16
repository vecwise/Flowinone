"""Tag evidence used by the two related-work rankings."""

import json

from sqlalchemy import text

from src.flowinone.bookmarks.auto_tags import AUTO_TAG_SOURCE

from .aliases import AliasMap, normalized, tag_display_sql
from .modes import DEFAULT_RULES, ModeService
from .quick_explore import TECHNICAL_TAG
from .recommendation_tag_roles import album_context_tag, translation_credit

BASELINE = 'baseline'
WEIGHTED_TAGS = 'weighted-tags-v1'
ALBUM_TAGS_ONLY = 'weighted-tags-v2'
ALBUM_RANKING = 'weighted-tags-v3.1'
EXCLUDED_TAG_SOURCES = f"('folder', 'chrome_folder', 'eagle_folder_member', '{AUTO_TAG_SOURCE}')"
GENERIC_TAGS = {
    'bookmarks bar', 'other bookmarks', 'mobile bookmarks', '書籤列', '其他書籤', '行動裝置書籤',
    'video', '影片', 'general', 'non-h',
    *(tag for rules in DEFAULT_RULES.values() for tag in rules['tags']),
}
AVAILABLE_EAGLE_IMAGE = """p.item_type='image' AND p.is_deleted=0
    AND NOT EXISTS (SELECT 1 FROM item_user_state u WHERE u.catalog_item_id=p.id AND u.hidden=1)
    AND EXISTS (SELECT 1 FROM catalog_origins o WHERE o.catalog_item_id=p.id
        AND o.stale=0 AND o.source_kind='eagle')"""
TAG_QUALITY = """(CASE it.source WHEN 'user' THEN 1.0
    WHEN 'eagle-refresh' THEN 0.85 WHEN 'eagle' THEN 0.85 ELSE 0.7 END)
    * COALESCE(MIN(1.0, MAX(0.0, it.confidence)), 1.0)
    * (CASE WHEN t.normalized_name LIKE 'language:%' OR t.normalized_name LIKE 'subtitle:%'
        OR t.normalized_name LIKE 'publisher:%' THEN 0.35 ELSE 1.0 END)"""


def useful_tag(label):
    return (bool(label) and ',' not in label and '\n' not in label and '\r' not in label
            and normalized(label) not in GENERIC_TAGS and not TECHNICAL_TAG.match(label))


def album_tag_matches(conn, service, item_id, scope, excluded, limit, *, clean=False, domain='',
                      exclude_translators=False):
    mode, mode_params = ModeService(service.database).predicate(scope.mode, 'p') if scope.mode else ('1', {})
    if 'eagle' not in scope.sources or not service._eagle_allowed():
        pages = '0'
    else:
        pages = f'{AVAILABLE_EAGLE_IMAGE} AND {mode}'
    # External albums can carry direct tags. For Eagle albums, resolve member
    # tags at the page, before the existing union has discarded page counts.
    label = tag_display_sql('t.name')
    page_site = ('AND NOT flowinone_tag_names_site(t.normalized_name,flowinone_site_domain(p.original_url))'
                 if clean else '')
    anchor_rows = conn.execute(text(f'''SELECT {label} AS label, MAX({TAG_QUALITY}) AS quality, NULL AS page
        FROM catalog_item_tags it JOIN catalog_tags t ON t.id=it.tag_id
        WHERE it.catalog_item_id=:anchor AND it.source NOT IN {EXCLUDED_TAG_SOURCES}
        GROUP BY label
        UNION ALL
        SELECT {label} AS label, MAX({TAG_QUALITY}) AS quality, p.id AS page
        FROM catalog_album_members m CROSS JOIN catalog_items p ON p.id=m.member_id
        CROSS JOIN catalog_item_tags it ON it.catalog_item_id=p.id CROSS JOIN catalog_tags t ON t.id=it.tag_id
        WHERE m.album_id=:anchor AND {pages} AND it.source NOT IN {EXCLUDED_TAG_SOURCES} {page_site}
        GROUP BY label,p.id'''), {**mode_params, 'anchor': item_id}).mappings()
    direct, page_weights = {}, {}
    for row in anchor_rows:
        tag = row['label']
        if not useful_tag(tag):
            continue
        if row['page'] is None:
            direct[tag] = row['quality']
        else:
            page_weights[tag] = page_weights.get(tag, 0) + row['quality']
    if not direct and not page_weights:
        return {}
    total = conn.execute(text(f'''SELECT count(*) FROM catalog_album_members m
        CROSS JOIN catalog_items p ON p.id=m.member_id WHERE m.album_id=:anchor AND {pages}'''),
        {**mode_params, 'anchor': item_id}).scalar() if page_weights else 0
    weights = {tag: max(direct.get(tag, 0), page_weights.get(tag, 0) / max(1, total))
               for tag in direct.keys() | page_weights.keys()}
    aliases = AliasMap(conn)
    terms = {}
    ordered = sorted(weights, key=lambda tag: (-weights[tag], tag))
    for tag in (ordered if clean else ordered[:48]):
        if weights[tag] <= 0:
            continue
        variants = aliases.variants('tag', tag)
        if clean and any(album_context_tag(value, domain) for value in variants):
            continue
        if exclude_translators and any(translation_credit(value) for value in variants):
            continue
        terms[tag] = variants
        if len(terms) == 48:
            break
    variants = {variant: tag for tag, values in terms.items() for variant in values}
    if not variants:
        return {}
    sql, scope_params = service.membership_query(scope)
    direct_item = 'CROSS JOIN catalog_items owner ON owner.id=it.catalog_item_id' if clean else ''
    direct_site = ('AND NOT flowinone_tag_names_site(t.normalized_name,flowinone_site_domain(owner.original_url))'
                   if clean else '')
    # The mode clause for member rows uses the same mode, with its own table alias.
    rows = conn.execute(text(f'''WITH eligible AS MATERIALIZED (
        SELECT id FROM ({sql}) scoped WHERE id NOT IN (SELECT value FROM json_each(:excluded))
    ), selected AS MATERIALIZED (
        SELECT t.id AS tag_id,j.value AS label,t.normalized_name
        FROM json_each(:variants) j JOIN catalog_tags t ON t.normalized_name=j.key
    ), direct AS (
        SELECT it.catalog_item_id AS id,t.label,MAX({TAG_QUALITY}) AS quality
        FROM selected t CROSS JOIN catalog_item_tags it ON it.tag_id=t.tag_id {direct_item}
        WHERE it.catalog_item_id IN (SELECT id FROM eligible) AND it.source NOT IN {EXCLUDED_TAG_SOURCES} {direct_site}
        GROUP BY it.catalog_item_id,t.label
    ), per_page AS MATERIALIZED (
        SELECT m.album_id AS id,t.label,p.id AS member,MAX({TAG_QUALITY}) AS quality
        FROM selected t CROSS JOIN catalog_item_tags it ON it.tag_id=t.tag_id
        CROSS JOIN catalog_album_members m ON m.member_id=it.catalog_item_id
        CROSS JOIN catalog_items p ON p.id=m.member_id
        WHERE m.album_id IN (SELECT id FROM eligible) AND {pages} AND it.source NOT IN {EXCLUDED_TAG_SOURCES} {page_site}
        GROUP BY m.album_id,t.label,p.id
    ), page_totals AS (
        SELECT m.album_id AS id, count(*) AS total FROM (SELECT DISTINCT id FROM per_page) hit
        CROSS JOIN catalog_album_members m ON m.album_id=hit.id CROSS JOIN catalog_items p ON p.id=m.member_id
        WHERE {pages} GROUP BY m.album_id
    ), evidence AS (
        SELECT id,label,quality,0 AS from_pages FROM direct
        UNION ALL SELECT pp.id,pp.label,sum(pp.quality)/pt.total,1 FROM per_page pp
        JOIN page_totals pt ON pt.id=pp.id GROUP BY pp.id,pp.label
    ), matches AS (
        SELECT id,label,max(quality) AS quality,max(from_pages) AS from_pages FROM evidence GROUP BY id,label
    ), frequency AS (SELECT label,count(*) AS total FROM matches GROUP BY label),
    scores AS (
        SELECT m.id,m.label,m.from_pages,
            MIN(m.quality,w.value)/(1.0 + 0.15*(f.total-1)) AS contribution
        FROM matches m JOIN frequency f USING(label) JOIN json_each(:anchor_weights) w ON w.key=m.label
    ), ranked AS (
        SELECT i.id,i.captured_at,sum(s.contribution) AS score
        FROM scores s JOIN catalog_items i ON i.id=s.id WHERE s.contribution>0
        GROUP BY i.id ORDER BY score DESC,i.captured_at DESC,i.id LIMIT :count
    )
    SELECT r.id,r.score,s.label,s.from_pages FROM ranked r JOIN scores s ON s.id=r.id
    WHERE s.contribution>0 ORDER BY r.score DESC,r.captured_at DESC,r.id,s.contribution DESC,s.label'''),
        {**scope_params, **mode_params, 'excluded': json.dumps(sorted(excluded)),
         'variants': json.dumps(variants), 'anchor_weights': json.dumps(weights), 'count': limit}).mappings()
    matches = {}
    for row in rows:
        matches.setdefault(row['id'], (row['score'], row['label'],
                                       bool(row['from_pages'] or row['label'] not in direct)))
    return matches
