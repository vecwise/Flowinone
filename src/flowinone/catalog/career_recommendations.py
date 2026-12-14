"""Related resources for the Career Collection's quick preview."""

from dataclasses import replace
from heapq import nlargest
import json
from typing import Literal
from unicodedata import normalize

from flask import current_app
from itsdangerous import BadData, URLSafeTimedSerializer
from pydantic import Field
from sqlalchemy import text

from src.flowinone.bookmarks.auto_tags import FOLDER_TAG_PREFIX
from src.flowinone.resource_library.canonical import hash_text
from src.flowinone.resource_library.models import utc_now_text
from src.flowinone.web.api import ApiInput

from .aliases import AliasMap, normalized
from .bookmark_recommendations import title_terms
from .collections import CAREER
from .recommendation_tag_roles import ORGANIZATION_TAGS, SITE_LABELS
from .search import compile_search


TARGET = f'collection:{CAREER.key}'
LIMIT = 3
_GENERIC_TAGS = ORGANIZATION_TAGS | SITE_LABELS | set(CAREER.terms)
_GENERIC_TITLE_TERMS = set().union(*(title_terms(term) for term in CAREER.terms))
Feedback = Literal['helpful', 'irrelevant']


class CareerFeedbackRequest(ApiInput):
    token: str = Field(min_length=1, max_length=1200)
    feedback: Feedback


def _signer():
    return URLSafeTimedSerializer(current_app.secret_key, salt='career-recommendation-feedback')


def _terms(title):
    return title_terms(normalized(normalize('NFKC', title or ''))) - _GENERIC_TITLE_TERMS


def _tags(value, aliases):
    tags = {}
    for label in json.loads(value or '[]'):
        key = normalized(label)
        if not key or key.startswith(FOLDER_TAG_PREFIX) or key in _GENERIC_TAGS:
            continue
        label = aliases.canonical('tag', label)
        key = normalized(label)
        if key and key not in _GENERIC_TAGS and not key.startswith(FOLDER_TAG_PREFIX):
            tags[key] = label
    return tags


def related_resources(service, anchor_id, query, *, limit):
    allowed = {'gallery': ('bookmarks',), 'resources': ('resources',)}
    sources = tuple(source for source in query.sources if source in allowed.get(query.scope, ('bookmarks', 'resources')))
    scope = replace(query, sources=sources, q='', cursor='', sort='recently_added', reverse=False)
    if not sources:
        return [], scope

    membership, params = service.membership_query(scope)
    if scope.unviewed:
        # Opening the preview can mark its anchor viewed before this request arrives.
        anchor_membership, anchor_params = service.membership_query(
            replace(scope, unviewed=False), candidate_ids=(anchor_id,),
        )
        membership += ' UNION ' + anchor_membership
        params.update(anchor_params)
    search, search_params = compile_search(service.database, [query.q], attribute_scope=query.attribute_scope)
    prefix = search + ', ' if search else 'WITH '
    search_join = 'LEFT JOIN search_ids hit ON hit.id=i.id' if search else ''
    query_match = 'hit.id IS NOT NULL' if search else '0'
    search_key = hash_text(normalized(query.q))
    with service.database.engine.connect() as conn:
        aliases = AliasMap(conn)
        rows = conn.execute(text(f"""{prefix}
            eligible AS MATERIALIZED ({membership})
            SELECT i.id, i.title, {query_match} AS query_match, feedback.feedback,
                (SELECT json_group_array(DISTINCT tag.name)
                 FROM catalog_item_tags it JOIN catalog_tags tag ON tag.id=it.tag_id
                 WHERE it.catalog_item_id=i.id) AS tags
            FROM eligible JOIN catalog_items i ON i.id=eligible.id
            {search_join}
            LEFT JOIN catalog_career_recommendation_feedback feedback
                ON feedback.anchor_id=:anchor_id AND feedback.search_key=:search_key AND feedback.item_id=i.id
            ORDER BY i.id
        """), {**params, **search_params, 'anchor_id': anchor_id, 'search_key': search_key}).mappings().all()

    anchor = next((row for row in rows if row['id'] == anchor_id), None)
    if anchor is None:
        return [], scope

    anchor_terms = _terms(anchor['title'])
    anchor_tags = _tags(anchor['tags'], aliases)
    scored = []
    for row in rows:
        if row['id'] == anchor_id:
            continue
        terms = _terms(row['title'])
        shared_terms = anchor_terms & terms
        title_score = 0.0
        if any(len(term) >= 3 for term in shared_terms) or len(shared_terms) >= 2:
            title_score = len(shared_terms) / len(anchor_terms | terms)
        shared_tags = sorted(anchor_tags.keys() & _tags(row['tags'], aliases).keys())
        if row['query_match'] or shared_tags or title_score:
            scored.append(((row['query_match'], len(shared_tags), title_score), row, shared_tags))

    top = nlargest(min(limit, LIMIT), scored, key=lambda match: match[0])
    if not top:
        return [], scope
    ids = tuple(row['id'] for _, row, _ in top)
    page = service.list(replace(scope, limit=len(ids)), candidate_ids=ids, include_facets=False, include_total=False)
    items = {item['id']: item for item in page['items']}
    signer = _signer()
    results = []
    for (_, _, title_score), row, shared_tags in top:
        item = items.get(row['id'])
        if item is None:
            continue
        reasons = []
        if row['query_match']:
            keyword = query.q if len(query.q) <= 48 else query.q[:47] + '…'
            reasons.append(f'符合搜尋「{keyword}」')
        if shared_tags:
            labels = '、'.join(anchor_tags[tag][:24] for tag in shared_tags[:2])
            reasons.append(f'共同標籤：{labels}')
        elif title_score:
            reasons.append('標題相近')
        results.append({**item, 'recommendation_reason': ' · '.join(reasons),
                        'career_feedback': row['feedback'],
                        'career_feedback_token': signer.dumps([anchor_id, row['id'], search_key])})
    return results, scope


def save_feedback(database, token, feedback):
    try:
        anchor_id, item_id, search_key = _signer().loads(token, max_age=48 * 3600)
    except BadData as exc:
        raise ValueError('推薦已失效，請重新開啟預覽。') from exc
    with database.write_transaction() as conn:
        updated = conn.execute(text("""INSERT INTO catalog_career_recommendation_feedback
            (anchor_id, item_id, search_key, feedback, updated_at)
            SELECT :anchor_id, :item_id, :search_key, :feedback, :now
            WHERE (SELECT COUNT(*) FROM catalog_items WHERE id IN (:anchor_id, :item_id)
                   AND is_deleted=0 AND browse_mode=:mode)=2
            ON CONFLICT(anchor_id, search_key, item_id) DO UPDATE SET
                feedback=excluded.feedback, updated_at=excluded.updated_at
        """), {'anchor_id': anchor_id, 'item_id': item_id, 'search_key': search_key,
               'feedback': feedback, 'now': utc_now_text(), 'mode': CAREER.mode})
        if not updated.rowcount:
            raise LookupError('這筆推薦已無法使用。')
