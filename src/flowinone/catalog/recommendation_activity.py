"""Signed recommendation attribution and idempotent local activity writes."""

import json
from typing import Literal
from urllib.parse import parse_qsl, urlencode, urlsplit
from uuid import uuid4

from flask import current_app, request
from itsdangerous import BadData, URLSafeTimedSerializer
from pydantic import Field, model_validator
from sqlalchemy import text

from src.flowinone.identifiers import utc_now_text
from src.flowinone.web.api import ApiInput, api_error, parse_json

from .http import bp, _database
from .recommendation_tags import AVAILABLE_EAGLE_IMAGE, WEIGHTED_TAGS


def _signer():
    return URLSafeTimedSerializer(current_app.secret_key, salt='catalog-recommendation-v1')


def _decode(token):
    try:
        return _signer().loads(token, max_age=48 * 3600)
    except BadData:
        return None


def with_recommendation(url, token):
    parts = urlsplit(url)
    pairs = [(key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True) if key != 'rec']
    return parts._replace(query=urlencode([*pairs, ('rec', token)])).geturl()


def prepare_cards(cards, scope, anchor_id, media, link_field, *, ranking=WEIGHTED_TAGS, rank_offset=0):
    if not cards:
        return
    batch = uuid4().hex
    signer = _signer()
    scope_key = scope.filter_signature()
    for rank, card in enumerate(cards, start=rank_offset + 1):
        token = signer.dumps({
            'batch_id': batch, 'rank': rank, 'anchor_id': anchor_id, 'item_id': card['id'],
            'media': media, 'mode': scope.mode, 'sources_json': json.dumps(scope.sources),
            'scope_key': scope_key, 'ranking': ranking,
        })
        card['recommendation_token'] = token
        card['reader_uri'] = card[link_field] = with_recommendation(card[link_field], token)


def visit_token(item_id, mode, media):
    token = request.args.get('rec', '')
    payload = _decode(token) if token and len(token) <= 1200 else None
    if payload and (payload['item_id'], payload['mode'], payload['media']) == (item_id, mode, media):
        return token
    return ''


def visit_context(item_id, query, media, *, observable, album_size=None):
    token = visit_token(item_id, query.mode, media)
    return {'token': token, 'observable': observable, 'album_size': album_size} if token else None


class ActivityInput(ApiInput):
    token: str = Field(min_length=1, max_length=1200)
    session_id: str = Field(pattern=r'^[a-f0-9]{32}$')
    action: Literal['impression', 'open', 'video', 'page']
    observable: bool | None = None
    album_size: int | None = Field(default=None, ge=1, le=10_000_000)
    video_seconds: float | None = Field(default=None, gt=0, le=172800, allow_inf_nan=False)
    video_duration: float | None = Field(default=None, gt=0, le=31536000, allow_inf_nan=False)
    member_id: str | None = Field(default=None, min_length=1, max_length=80)

    @model_validator(mode='after')
    def validate_measurement(self):
        expected = {
            'impression': set(), 'open': {'observable', 'album_size'},
            'video': {'video_seconds', 'video_duration'}, 'page': {'member_id'},
        }[self.action]
        supplied = self.model_fields_set - {'token', 'session_id', 'action'}
        if not supplied <= expected:
            raise ValueError('事件帶有不適用的量測欄位。')
        if ((self.action == 'open' and self.observable is None)
                or (self.action == 'video' and None in (self.video_seconds, self.video_duration))
                or (self.action == 'page' and self.member_id is None)):
            raise ValueError('事件缺少必要的量測欄位。')
        return self


@bp.post('/api/catalog/recommendation-activity')
def recommendation_activity():
    event = parse_json(ActivityInput)
    card = _decode(event.token)
    if card is None:
        return api_error('推薦已失效，請重新整理。', 400)
    if ((event.action == 'video' and card['media'] != 'video')
            or ((event.action == 'page' or event.album_size is not None) and card['media'] != 'album')):
        return api_error('推薦與量測的媒體類型不符。', 400)
    now = utc_now_text()
    values = {**card, 'session': event.session_id, 'now': now, 'member': event.member_id,
              'impression': now if event.action == 'impression' else None,
              'opened': now if event.action != 'impression' else None,
              'observable': 1 if event.action in {'video', 'page'} else event.observable,
              'album_size': event.album_size, 'seconds': event.video_seconds, 'duration': event.video_duration}
    with _database().write_transaction() as conn:
        if event.member_id and not conn.execute(text(f'''SELECT 1 FROM catalog_album_members m
            JOIN catalog_items p ON p.id=m.member_id
            WHERE m.album_id=:item_id AND p.id=:member AND p.browse_mode=:mode AND {AVAILABLE_EAGLE_IMAGE}'''),
            values).scalar():
            return api_error('這張圖片不在推薦的圖集內。', 404)
        recorded = conn.execute(text('''INSERT INTO catalog_recommendation_activity
            (batch_id,rank,anchor_id,item_id,media,mode,sources_json,scope_key,ranking,session_id,
             impression_at,opened_at,observable,video_seconds,video_duration,album_size)
            SELECT :batch_id,:rank,:anchor_id,:item_id,:media,:mode,:sources_json,:scope_key,:ranking,:session,
                :impression,:opened,:observable,:seconds,:duration,:album_size
            WHERE EXISTS(SELECT 1 FROM catalog_items WHERE id=:anchor_id AND is_deleted=0)
              AND EXISTS(SELECT 1 FROM catalog_items WHERE id=:item_id AND is_deleted=0)
            ON CONFLICT(batch_id,rank) DO UPDATE SET
                session_id=CASE WHEN catalog_recommendation_activity.impression_at IS NULL
                              AND excluded.impression_at IS NOT NULL THEN excluded.session_id
                              ELSE catalog_recommendation_activity.session_id END,
                impression_at=COALESCE(catalog_recommendation_activity.impression_at,excluded.impression_at),
                opened_at=COALESCE(catalog_recommendation_activity.opened_at,excluded.opened_at),
                observable=COALESCE(MAX(catalog_recommendation_activity.observable,excluded.observable),
                                    catalog_recommendation_activity.observable,excluded.observable),
                video_duration=CASE WHEN excluded.video_seconds>COALESCE(catalog_recommendation_activity.video_seconds,0)
                                    THEN excluded.video_duration ELSE catalog_recommendation_activity.video_duration END,
                video_seconds=COALESCE(MAX(catalog_recommendation_activity.video_seconds,excluded.video_seconds),
                                      catalog_recommendation_activity.video_seconds,excluded.video_seconds),
                album_size=COALESCE(catalog_recommendation_activity.album_size,excluded.album_size)'''), values)
        if not recorded.rowcount:
            return api_error('推薦的作品已移除。', 404)
        if event.member_id:
            conn.execute(text('''INSERT OR IGNORE INTO catalog_recommendation_pages(batch_id,rank,member_id,viewed_at)
                VALUES(:batch_id,:rank,:member,:now)'''), values)
    return '', 204
