"""Scoped progress endpoints and adapters for the existing media readers."""
from dataclasses import replace
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from src.flowinone.web.browse_urls import safe_browse_return
from flask import abort, redirect, request
from pydantic import Field, StrictBool, StrictStr
from werkzeug.datastructures import MultiDict
from sqlalchemy import text
from .http import bp, _database
from .reading import ReadingService
from .recommendation_activity import visit_token, with_recommendation
from .query import CatalogQuery
from .query_params import query_from_params, query_pairs
from src.flowinone.web.api import ApiInput, api_error, parse_json
from src.flowinone.web.browse_modes import apply_mode_preference, current_mode
from src.flowinone.web.browse_sources import current_sources, explicit_sources


class ProgressInput(ApiInput):
    position: float = Field(default=0,ge=0,le=31536000,allow_inf_nan=False)
    duration: float = Field(default=0,ge=0,le=31536000,allow_inf_nan=False)
    member_id: StrictStr = Field(default='',max_length=80)
    completed: StrictBool | None = None
    query: dict = Field(default_factory=dict,max_length=50)
    context: dict | None = Field(default=None,max_length=50)
    observed_at: int | None = None


def scope(query=None,*,keep_cursor=False):
    query = apply_mode_preference(query) if query else CatalogQuery.create(
        mode=current_mode(), sources=current_sources())
    return query if keep_cursor else replace(query, cursor='')


def return_context():
    parsed=urlsplit(safe_browse_return(request.args.get('return_to')) or '')
    if parsed.path != '/navigator/' and not parsed.path.startswith('/albums/'):
        return None
    params=MultiDict(parse_qsl(parsed.query))
    if str(params.get('target','')).startswith('eagle_folder:'):
        outer=urlsplit(safe_browse_return(params.get('return_to')) or '')
        if outer.path=='/navigator/':
            params=MultiDict(parse_qsl(outer.query))
    try:
        query=query_from_params(params)
    except ValueError:
        return None
    return scope(query,keep_cursor=True)


@bp.get('/api/catalog/items/<item_id>/progress')
def reading_progress_get(item_id):
    service=ReadingService(_database())
    try:
        service.require(item_id,scope())
        return {'progress':service.get(item_id)}
    except LookupError as exc:
        return api_error(str(exc),404)


@bp.post('/api/catalog/items/<item_id>/progress')
def reading_progress_update(item_id):
    payload=parse_json(ProgressInput)
    try:
        query=scope(CatalogQuery.create(**{'sources':current_sources(), 'mode':current_mode(), **payload.query}))
        context=scope(CatalogQuery.create(**{'sources':query.sources, 'mode':query.mode, **payload.context}),
                      keep_cursor=True) if payload.context is not None else None
        return {'progress':ReadingService(_database()).save(item_id,query,position=payload.position,
            duration=payload.duration,member_id=payload.member_id,completed=payload.completed,
            context=context,observed_at=payload.observed_at)}
    except LookupError as exc:
        return api_error(str(exc),404)
    except (ValueError,TypeError) as exc:
        return api_error(str(exc),400)


@bp.get('/catalog/items/<item_id>/resume/')
def reading_resume(item_id):

    service=ReadingService(_database())
    context=return_context()
    if context is None:
        import json
        progress=service.get(item_id)
        context=scope(CatalogQuery.create(**json.loads(progress['context_json'])),keep_cursor=True) if progress else scope()
        if (sources := explicit_sources()) and sources != context.sources:
            context = replace(context, sources=sources, cursor='')
    try:
        back = safe_browse_return(request.args.get('return_to'))
        target = urlsplit(back or '')
        if target.path != '/navigator/' or dict(parse_qsl(target.query)).get('album_reading'):
            back = '/navigator/?' + urlencode(query_pairs(context, cursor=context.cursor))
        focus_thumbnail = request.args.get('focus_thumbnail') or None
        destination=service.resume_url(item_id,context,return_to=back,member_id=focus_thumbnail)
        if not destination:
            abort(404,description='上次的頁面已不在目前範圍，請從圖集重新選擇。')
        if context.channel == 'video' and destination.startswith(('/video/', '/EAGLE_video/')):
            from .video_playback import video_watch_url
            return redirect(video_watch_url(item_id, context.mode, back))
        if not destination.startswith(('/navigator/', '/albums/')):
            destination+=('&' if '?' in destination else '?')+urlencode({'return_to':back})
        elif destination.startswith('/albums/') and (focus_thumbnail or request.args.get('open_viewer') == '1'):
            target = urlsplit(destination)
            action = 'focus_thumbnail' if focus_thumbnail else 'open_viewer'
            destination = urlunsplit(target._replace(query=target.query + f'&{action}=1&resume_scroll=0'))
        if destination.startswith('/albums/') and (token := visit_token(item_id, context.mode, 'album')):
            destination = with_recommendation(destination, token)
        return redirect(destination)
    except LookupError as exc:
        abort(404,description=str(exc))


def album_reader(query, context, *, return_to=None, include_next=True):
    service=ReadingService(_database());album=service.album_id(query)
    if not album:
        return None
    try:
        pages=service.album_pages(service.album_query(album,query))
    except (ValueError,LookupError):
        return None
    return {'item_id':album,'query':query.public_dict(),'context':context.public_dict() if context else None,
            'pages':[p['id'] for p in pages],'progress':service.get(album),
            'next':service.next_album(album,context,return_to=return_to) if context and include_next else None,
            'resume_page':request.args.get('resume_page','')}


def media_reader(item_id):
    from src.flowinone.web.detail_recommendations import detail_query
    if not item_id:
        return None
    service=ReadingService(_database())
    query=detail_query()
    try:
        item=service.require(item_id, CatalogQuery.create(mode=query.mode, sources=query.sources))
    except LookupError:
        return None
    if item['item_type']=='image':
        album=service.album_id(query)
        if not album:
            return None
        context=return_context()
        return {'item_id':album,'member_id':item_id,'query':query.public_dict(),
            'context':context.public_dict() if context else None,'progress':service.get(album)}
    return {'item_id':item_id,'query':query.public_dict(),'context':query.public_dict(),'progress':service.get(item_id)}


def continuing_works(mode,sources):
    service=ReadingService(_database());query=CatalogQuery.create(mode=mode,sources=sources)
    with _database().engine.connect() as conn:
        recent=conn.execute(text('SELECT item_id FROM catalog_reading_progress WHERE completed=0 AND position>0 ORDER BY updated_at DESC LIMIT 30')).scalars().all()
    items=[]
    for item_id in recent:
        if service.visible(item_id,query):
            items.append(service.catalog.get(item_id))
        if len(items)>=6:
            break
    service.decorate(items)
    return items
