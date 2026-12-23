"""Navigator and duplicate review pages plus Catalog registration."""

from __future__ import annotations

import secrets
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from src.flowinone.web.browse_urls import safe_browse_return
from flask import Flask, abort, current_app, flash, g, jsonify, redirect, render_template, request, url_for
from werkzeug.datastructures import MultiDict

from src.file_handler.eagle_integration import is_eagle_available
from src.flowinone.config import CHROME_BOOKMARK_PATH

from src.flowinone.web.ui import browse_view, render_album_detail, render_catalog_browse, render_gallery_batch
from src.flowinone.web.browse_modes import apply_mode_preference, current_mode
from src.flowinone.web.browse_sources import SOURCE_OPTIONS, current_sources, explicit_sources

from . import api as _api  # Register JSON routes on the shared Blueprint.
from . import classification_web as _classification_web
from . import navigation
from . import mode_web as _mode_web
from . import collection_web as _collection_web
from . import directory_web as _directory_web
from . import face_web as _face_web  # noqa: F401
from . import face_conflicts as _face_conflicts  # noqa: F401
from . import home_web as _home_web
from . import home_preferences_web as _home_preferences_web
from . import reading_web as _reading_web
from . import video_web as _video_web
from . import preference_web as _preference_web
from . import media_review_web as _media_review_web
from . import album_credit_review_web as _album_credit_review_web
from . import series_preview_web as _series_preview_web
from . import album_detail as _album_detail
from .albums import album_content_query, set_album_cover
from .browse import CatalogService
from .classification import ClassificationService
from .commands import register_catalog_commands
from .http import bp, _database
from .home_cache import build_lock, on_demand
from .presentation import SOURCE_LABELS, bookmark_source_health as _bookmark_source_health, visible_items
from .query import COPY_STATUS_LABELS, CATALOG_SOURCES, CatalogQuery
from .query_params import query_from_params, query_pairs
from .reading import ReadingService
from .recommendation_activity import prepare_cards, visit_context, visit_token
from .recommendation_tags import ALBUM_RANKING
from .preferences import PreferenceChanged
from .media import MEDIA_LABELS
from .channels import CHANNEL_LABELS, MEDIA_CHANNELS, MODE_CHANNELS
from .modes import MODES
from .similarity import CatalogSimilarityService
from .sync import CatalogSyncService
from .eagle_library import EagleLibraryService
from .targets import BrowseTargetService
from .workbench import library_counts, sidebar_context
from .collections import all_collections, get_collection

NAVIGATOR_SCOPE_SOURCES = {
    "gallery": tuple(source for source in CATALOG_SOURCES if source != "resources"),
    "all": CATALOG_SOURCES,
}


def _classification_fields():
    from .classification import field_choices
    with _database().engine.connect() as conn:
        return [field for field in field_choices(conn) if field['key'] != 'browse_mode']
ITEM_TYPE_LABELS = {
    "image": "圖片",
    "video": "影片",
    "bookmark": "網頁",
    "article": "文章",
    "web_page": "網頁",
    "pdf": "PDF",
    "github": "GitHub",
    "social_post": "社群貼文",
    "file": "檔案",
    "folder": "資料夾",
    "album": "漫畫／圖集",
    "unknown": "其他",
}




def _navigator_query(params=None) -> CatalogQuery:
    try:
        args = request.args if params is None else params
        query = query_from_params(args, scopes=("all", "gallery"))
        if not args.get('sort') and not query.q:
            sort = 'daily'
            if query.album_reading:
                sort = 'page_order'
            elif query.target.startswith('collection:dir-manual-'):
                sort = 'manual_order'
            elif query.target.startswith(('collection:series-', 'collection:dir-series-')):
                sort = 'series_order'
            query = CatalogQuery.create(**{**query.public_dict(), 'sort': sort})
        return apply_mode_preference(query if query.mode else replace(query, mode=current_mode()))
    except ValueError as exc:
        abort(400, description=str(exc))


def _navigator_query_pairs(query: CatalogQuery, *, cursor: str | None = None) -> list[tuple[str, str]]:
    pairs = query_pairs(query, cursor=cursor,
                       return_to=_album_return_url() if not query.channel or query.album_reading else None)
    if navigation.current_entry() and not query.album_reading:
        pairs.append(('entry', request.args['entry']))
        if request.args.get('columns') in navigation.COLUMNS:
            pairs.append(('columns', request.args['columns']))
    return pairs


def _album_return_url():
    value = safe_browse_return(request.args.get("return_to"))
    path = urlsplit(value).path if value else ''
    if path in {'/navigator/', '/EAGLE_folders/'} or path.startswith(('/EAGLE_folder/', '/EAGLE_video/', '/watch/', '/collections/', '/home/', '/faces/', '/albums/')):
        return value
    return None


def _video_browse(query: CatalogQuery) -> bool:
    return query.channel == "video" and not query.target.startswith("collection:")


def _album_browse(query: CatalogQuery) -> bool:
    return query.channel == 'album' and not query.album_reading and not query.target.startswith('collection:')


def _mixed_browse(query: CatalogQuery) -> bool:
    return not query.channel and query.scope == 'all' and not query.target.startswith('collection:')


def _navigator_url(query: CatalogQuery, *, cursor: str | None = None, keep_view: bool = False) -> str:
    pairs = _navigator_query_pairs(query, cursor=cursor)
    masonry_browse = _album_browse(query) or _mixed_browse(query)
    if navigation.current_entry() or keep_view or _video_browse(query) or _album_browse(query) or (masonry_browse and request.args.get('view') == 'grid'):
        default_view = 'masonry' if masonry_browse else 'grid'
        view = browse_view(default=default_view)
        if view != default_view or (query.album_reading and request.args.get('view') == 'grid'):
            pairs.append(("view", view))
    if request.args.get("shape") in {"landscape", "portrait", "square"}:
        pairs.append(("shape", request.args["shape"]))
    if request.args.get("names") in {"auto", "show", "hide"}:
        pairs.append(("names", request.args["names"]))
    context = getattr(g, "navigator_context", None)
    if context and apply_mode_preference(CatalogQuery.create(**context["query"])).signature() == query.signature():
        pairs.append(("context", context["id"]))
    path = getattr(g, 'album_path', None) if query.album_reading else None
    if path and (token := visit_token(g.album_item_id, query.mode, 'album')):
        pairs.append(('rec', token))
    return f"{path or url_for('catalog.navigator_page')}?{urlencode(pairs)}"


def _quick_filter_url(query: CatalogQuery, **changes) -> str:
    values = query.public_dict()
    values.update(changes)
    if values.get('album_reading') and not str(values.get('target') or '').startswith('eagle_folder:'):
        values['album_reading'] = False
    values["cursor"] = ""
    return _navigator_url(CatalogQuery.create(**values), keep_view=browse_view() == 'masonry')


def _search_mode_links(query: CatalogQuery) -> list[tuple[str, str]]:
    channel = query.channel if query.channel in MEDIA_CHANNELS else ''
    return [
        (label, _navigator_url(replace(query, mode=mode, channel=channel, cursor=''), keep_view=True)
         + '&resume_scroll=0')
        for mode, label in MODES if mode != query.mode and mode != 'music'
    ]


def _with_scope(query: CatalogQuery, scope: str) -> CatalogQuery:
    values = query.public_dict()
    values.update({"scope": scope, "sources": NAVIGATOR_SCOPE_SOURCES[scope], "cursor": ""})
    return apply_mode_preference(CatalogQuery.create(**values))


def _gallery_home(query: CatalogQuery) -> bool:
    return not any((query.q, query.item_type, query.media if query.channel not in MEDIA_CHANNELS else '', query.folder, query.bookmark_group, query.target,
                    query.tags, query.attribute, query.site_domain, query.copy_status,
                    query.favorite, query.unviewed, query.duration_min is not None,
                    query.duration_max is not None, query.added_from, query.added_to,
                    query.cursor, query.sort not in {"recently_added", "daily"}, query.reverse, query.archive == "archived"))


def _gallery_filter_chips(query: CatalogQuery) -> list[dict]:
    chips = []

    def add(label, **changes):
        chips.append({"label": label, "url": _quick_filter_url(query, **changes)})

    if query.q:
        add(f"搜尋：{query.q}", q="")
    if query.target and not (query.album_reading or query.target.startswith('collection:')):
        target = g.navigator_target
        add(f"{target['prefix']}：{target['label']}", target="")
    for tag in query.tags:
        add(tag, tags=tuple(value for value in query.tags if value != tag))
    if query.copy_status:
        add(COPY_STATUS_LABELS[query.copy_status], copy_status='')
    if query.site_domain:
        add(f'原始網站：{query.site_domain}', site_domain='')
    if query.attribute:
        from .classification import ClassificationService
        labels = {f['key']: f['label'] for f in ClassificationService(_database()).settings()['fields']}
        for value in query.attribute:
            key, name = value.split('=', 1)
            add(f"{labels.get(key, key)}：{name}" + ('（成員包含）' if query.attribute_scope == 'members' else ''),
                attribute=tuple(v for v in query.attribute if v != value))
    if query.media and query.channel not in MEDIA_CHANNELS:
        add(MEDIA_LABELS[query.media], media="")
    if query.item_type:
        add(ITEM_TYPE_LABELS.get(query.item_type, query.item_type), type="", item_type="")
    if query.folder:
        add(f"資料夾：{query.folder}", folder="")
    if query.favorite:
        add("只看最愛", favorite=False)
    if query.unviewed:
        add("尚未瀏覽", unviewed=False)
    if query.archive == "archived":
        add("已封存的 Chrome 書籤", archive="active")
    if query.duration_min is not None or query.duration_max is not None:
        minimum = query.duration_min if query.duration_min is not None else 0
        maximum = query.duration_max if query.duration_max is not None else "不限"
        add(f"長度：{minimum}–{maximum} 秒", duration_min=None, duration_max=None)
    if query.added_from or query.added_to:
        add(f"加入日期：{query.added_from or '不限'}–{query.added_to or '不限'}", added_from="", added_to="")
    return chips


def _navigator_topics(
    service: CatalogService, query: CatalogQuery, facets: dict, *, active_sources: tuple[str, ...],
) -> list[dict]:
    """Use a bounded facet pool and existing browse filters for topic discovery."""
    from .quick_explore import topic_queries

    show_previews = _gallery_home(query)
    prepare_previews = show_previews and query.channel == 'video'
    topics = []
    with on_demand():
        for tag, topic_query in topic_queries(replace(query, sources=active_sources), facets):
            preview = show_previews and len(topics) < 3
            topic_query = replace(topic_query, limit=3 if preview else 1)
            page = service.list(
                topic_query, include_facets=False, include_items=preview,
                prepare_first_page=prepare_previews and preview,
            )
            if not page["total_estimate"]:
                continue
            items = visible_items(service, page, topic_query) if preview else []
            # Topics replace a typed destination while retaining other browse filters.
            target = _quick_filter_url(query, tags=topic_query.tags, tag_mode="any", target="")
            preview_target = _quick_filter_url(
                query, tags=topic_query.tags, tag_mode="any", target="", limit=max(query.limit, len(items)),
            )
            topics.append({
                "name": tag["name"], "count": page["total_estimate"], "url": target,
                "selected": topic_query.tags[0] in query.tags,
                "items": [
                    {**item, "browse_url": f"{preview_target}#item-{item['id']}"}
                    for item in items
                ],
            })
    return topics


def _navigator_extras(service, query, effective_query, payload, active_sources):
    if not active_sources or query.album_reading:
        return [], [], ''
    topics = _navigator_topics(service, query, payload['facets'], active_sources=active_sources)
    if _video_browse(query):
        return topics, [], ''
    from .quick_explore import build_rows

    with on_demand():
        rows, clear_url = build_rows(
            service, query, effective_query, payload['total_estimate'],
            lambda **changes: _quick_filter_url(query, **changes) + '&resume_scroll=0',
        )
    return topics, rows, clear_url


def _navigator_stats(service, query, effective_query, active_sources, collection):
    with build_lock(service.database, 'navigator', service._navigator_cache_context(effective_query)), on_demand():
        payload = service.list(effective_query, include_items=False, include_explore_choices=True) if active_sources else {
            'total_estimate': 0, 'facets': service.facets(query),
        }
        topics, rows, clear_url = _navigator_extras(service, query, effective_query, payload, active_sources)
    return render_template(
        'components/_navigator_stats.html', query=query, topics=topics, gallery_home=_gallery_home(query),
        explore_rows=rows, explore_clear_url=clear_url, topic_clear_url=_quick_filter_url(query, tags=()),
        video_browse=_video_browse(query),
        total=payload['total_estimate'], item_type_labels=ITEM_TYPE_LABELS, collection=collection, payload=payload,
        bookmark_source_health=_navigator_bookmark_health(query, payload),
        eagle_available='eagle' not in query.sources or 'eagle' in active_sources,
    )


def _navigator_bookmark_health(query, payload):
    if 'bookmarks' not in query.sources:
        return None
    facets = payload['facets']
    return _bookmark_source_health(
        Path(CHROME_BOOKMARK_PATH), facets['sync'].get('bookmarks', {}), facets['sources'].get('bookmarks', 0),
    )


def _navigator_recent_sessions(service: CatalogService, query: CatalogQuery) -> list[dict]:
    sessions = []
    for session in service.recent_sessions(12):
        saved_query = dict(session.get("query") or {})
        saved_channel = saved_query.get('channel') or ''
        if saved_channel != query.channel and (query.channel or saved_channel in MODE_CHANNELS):
            continue
        if saved_query.get('mode') and saved_query['mode'] != query.mode:
            continue
        scope = saved_query.get("scope") or "all"
        if scope not in NAVIGATOR_SCOPE_SOURCES:
            scope = "all"
        saved_query["scope"] = scope
        saved_query["sources"] = tuple(
            source for source in saved_query.get("sources") or ()
            if source in NAVIGATOR_SCOPE_SOURCES[scope]
        ) or NAVIGATOR_SCOPE_SOURCES[scope]
        original_query = CatalogQuery.create(**saved_query)
        normalized_query = replace(original_query, mode=original_query.mode or 'general')
        session_query = apply_mode_preference(normalized_query)
        if session_query != normalized_query:
            session = {**session, "cursor": "", "scroll_position": 0, "focused_item_id": None}
        elif not original_query.mode and (session.get('cursor') or original_query.cursor):
            try:
                old = replace(original_query, cursor=session.get('cursor') or original_query.cursor)
                boundary = service._decode_cursor(old)
                rebound = service._encode_cursor(session_query, boundary['sort'], boundary['id'])
                session = {**session, 'cursor': rebound}
            except (ValueError, KeyError):
                session = {**session, 'cursor': '', 'scroll_position': 0, 'focused_item_id': None}
        meaningful = bool(
            session_query.q
            or session_query.item_type
            or session_query.media
            or session_query.tags
            or session_query.copy_status or session_query.site_domain
            or session_query.target
            or session_query.favorite
            or session_query.unviewed
            or session_query.archive == "archived"
            or session_query.duration_min is not None
            or session_query.duration_max is not None
            or session_query.sources != NAVIGATOR_SCOPE_SOURCES[scope]
            or session_query.sort not in {"recently_added", "daily"}
            or session_query.reverse
            or session.get("focused_item_id")
            or session_query.cursor
            or session.get("scroll_position")
        )
        if not meaningful:
            continue
        session["url"] = (
            _navigator_url(session_query, cursor=session.get("cursor") or session_query.cursor)
            + f"&resume_scroll={max(0, int(session.get('scroll_position') or 0))}"
        )
        if session.get("focused_item_id"):
            from .modes import ModeService
            if not ModeService(_database()).matching_ids([session['focused_item_id']], session_query.mode):
                continue
            if session_query.channel and not service.matching_ids(session_query, [session['focused_item_id']]):
                continue
            session["url"] += f"#item-{session['focused_item_id']}"
            try:
                session["focused_title"] = service.get(session["focused_item_id"])["title"]
            except LookupError:
                session["focused_title"] = None
        session["summary"] = _saved_search_summary(session_query)
        try:
            session["updated_display"] = datetime.fromisoformat(
                str(session.get("updated_at") or "").replace("Z", "+00:00")
            ).astimezone().strftime("%Y-%m-%d %H:%M")
        except ValueError:
            session["updated_display"] = session.get("updated_at") or ""
        sessions.append(session)
        if len(sessions) == 3:
            break
    return sessions


def _saved_search_summary(query: CatalogQuery) -> str:
    details = []
    if query.attribute:
        details.append('分類：' + '、'.join(query.attribute) + ('（成員包含）' if query.attribute_scope == 'members' else ''))
    if query.target:
        try:
            target = BrowseTargetService(_database()).describe(query.target)
            details.append(f"{target['prefix']}：{target['label']}")
        except LookupError:
            details.append("已失效的瀏覽入口")
    if query.q:
        details.append(f"「{query.q}」")
    if query.tags:
        details.append(f"標籤：{', '.join(query.tags)}")
    if query.copy_status:
        details.append(COPY_STATUS_LABELS[query.copy_status])
    if query.site_domain:
        details.append(f'原始網站：{query.site_domain}')
    if query.favorite:
        details.append("我的最愛")
    if query.unviewed:
        details.append("尚未瀏覽")
    if query.archive == "archived":
        details.append("已封存書籤")
    if query.item_type:
        details.append(ITEM_TYPE_LABELS.get(query.item_type, query.item_type))
    if query.media:
        details.append(MEDIA_LABELS[query.media])
    if query.folder:
        details.append(f"資料夾：{query.folder}")
    return " · ".join(details) or "篩選瀏覽"


def _navigator_saved_searches(service: CatalogService, current: CatalogQuery) -> list[dict]:
    saved_searches = []
    for saved in service.list_saved_searches():
        query = CatalogQuery.create(**(saved.get("query") or {}))
        if query.channel != current.channel and (current.channel or query.channel in MODE_CHANNELS):
            continue
        if query.mode and query.mode != current.mode:
            continue
        saved["url"] = url_for(
            "catalog.navigator_saved_view", saved_search_id=saved["id"],
        )
        saved["scope_label"] = "素材" if query.scope == "gallery" else "全部內容"
        saved["summary"] = _saved_search_summary(query)
        saved_searches.append(saved)
    return saved_searches


@bp.get("/navigator/views/<saved_search_id>/")
def navigator_saved_view(saved_search_id: str):
    """Open a named view through its stable, shareable local URL."""
    try:
        saved = CatalogService(_database()).get_saved_search(saved_search_id)
    except LookupError:
        abort(404)
    query = apply_mode_preference(CatalogQuery.create(**saved["query"]))
    target = _navigator_url(query, keep_view=True)
    return redirect(f"{target}&context={saved_search_id}")


@bp.get('/home/')
@bp.get('/home/<mode>/')
def collection_home(mode=None):
    """Explore themed Collections, without rendering individual Catalog items."""
    return _home_web.render_home(mode)


@bp.get('/collections/<collection_key>/')
def collection_entry(collection_key):
    try:
        collection = get_collection(collection_key)
    except LookupError:
        abort(404, description='找不到這個 Collection。')
    if collection.key.startswith('series-'):
        from .series import series_query
        query = series_query(collection.key, collection.default_media, _navigator_query())
        return redirect(_navigator_url(query, keep_view=browse_view() == 'masonry'))
    if collection.key.startswith('dir-'):
        return _directory_web.open_directory_entry(collection)
    topic = collection.key.startswith('topic-')
    recent = collection.key.startswith('auto-') and (collection.rules or {}).get('relative_days')
    query = apply_mode_preference(CatalogQuery.create(
        target=f'collection:{collection.key}', media=collection.default_media,
        sort='recently_added' if recent else 'daily',
        mode=current_mode() if request.args.get('mode') else collection.mode,
        sources=current_sources(),
        presentation='works' if topic or collection.key.startswith('auto-') or request.args.get('presentation') == 'works' else '',
        archive=(collection.rules or {}).get('filters', {}).get('archive'),
    ))
    if query.mode != collection.mode:
        return redirect(url_for('catalog.collection_home', mode=query.mode, source=explicit_sources()))
    if 'prefetch' not in request.headers.get('Sec-Purpose',''):
        from .home_preferences import HomePreferenceService
        HomePreferenceService(_database()).visit(collection)
    return redirect(_navigator_url(query, keep_view=browse_view() == 'masonry'))


@bp.get("/navigator/", strict_slashes=False)
def navigator_page():
    if request.args.get("manage") == "1":
        pairs = [(key, value) for key, value in request.args.items(multi=True) if key != "manage"]
        return_url = url_for("catalog.navigator_page") + ("?" + urlencode(pairs) if pairs else "")
        return redirect(url_for("local.source_management", return_to=return_url) + "#collection-maintenance")
    query = _navigator_query()
    service = CatalogService(_database())
    album = None
    if query.album_reading:
        try:
            item_id = ReadingService(_database()).album_id(query)
            album = _visible_album(service, item_id, query) if item_id else None
        except ValueError as exc:
            abort(400, description=str(exc))
    return _navigator_results(service, query, album=album)


def _visible_album(service, item_id, query):
    scope = CatalogQuery.create(channel='album', sources=query.sources, archive=query.archive)
    if not service.matching_ids(scope, [item_id]):
        return None
    try:
        item = service.get(item_id)
    except LookupError:
        return None
    cards = visible_items(service, {'items': [item]}, replace(scope, mode=item['browse_mode']))
    return cards[0] if cards and cards[0]['launch_source'] in scope.sources else None


@bp.get('/api/albums/<item_id>/members/<member_id>/menu')
def reader_menu(item_id, member_id):
    service = CatalogService(_database())
    query = CatalogQuery.create(mode=current_mode(), sources=('eagle',), channel='album')
    album = _visible_album(service, item_id, query)
    if not album or not album['is_eagle_album']:
        abort(404)
    meta = service.get_origins_for_items([item_id])[item_id]['eagle']['metadata']
    scope = album_content_query(meta['library_signature'], meta['folder_id'], mode=album['browse_mode'], item_type='image')
    if not service.matching_ids(scope, [member_id]):
        abort(404)
    cards = visible_items(service, {'items': [service.get(member_id)]}, scope)
    if not cards:
        abort(404)
    return render_template('components/_reader_actions.html', item=dict(cards[0], catalog_item=True),
                           cover_album=album, query=scope, reader_menu=True)


@bp.get('/albums/<item_id>/original')
def album_original(item_id):
    service = CatalogService(_database())
    query = CatalogQuery.create(mode=current_mode(), sources=('eagle',), channel='album')
    album = _visible_album(service, item_id, query)
    if not album or not album['is_eagle_album']:
        abort(404)
    return {'url': _album_detail._album_original(service, album)}


@bp.route('/albums/<item_id>/', methods=['GET', 'POST'])
def album_page(item_id):
    params = MultiDict(request.args)
    # The path identifies the work. Reader parameters cannot select another album.
    for key in ('target', 'album_reading'):
        params.pop(key, None)
    params['channel'] = 'album'
    params['mode'] = current_mode()
    query = _navigator_query(params)
    service = CatalogService(_database())
    album = _visible_album(service, item_id, query)
    if album is None:
        abort(404, description='找不到目前模式與來源範圍內的圖集。')

    error = None
    if request.method == 'POST':
        try:
            _classification_web.save_classification_form(
                ClassificationService(_database()), item_id, _album_detail.EDITABLE_FIELDS)
        except LookupError:
            abort(404)
        except ValueError as exc:
            error = str(exc)
        else:
            flash('作品資料已儲存。', 'classification')
            return redirect(request.full_path.rstrip('?') + '#album-title', code=303)

    if album['is_eagle_album']:
        origins = service.get_origins_for_items([item_id], archive=query.archive)
        folder = origins[item_id]['eagle']['metadata']
        reader = album_content_query(folder['library_signature'], folder['folder_id'])
        # Pages belong to this album even when the incoming list used another mode.
        params['mode'] = album['browse_mode']
        params['target'] = reader.target
        params['album_reading'] = '1'
        if not params.get('sort'):
            params['sort'] = 'page_order'
        return _navigator_results(service, _navigator_query(params), album=album, classification_error=error)

    context = _album_detail.detail_context(service, album, query, _album_return_url(), external=True)
    prepare_cards(context['related'], _album_detail.search_scope(query), item_id, 'album', 'album_detail_uri',
                  ranking=ALBUM_RANKING)
    return render_album_detail(
        album_detail=context, title=f"{album['title']} · Flowinone", query=query,
        recommendation_visit=visit_context(item_id, query, 'album', observable=False),
        payload={'items': [], 'total_estimate': 0}, next_url=None, view='grid',
        **_album_detail.editor_context(_classification_fields(), request.full_path.rstrip('?'), error),
    ), 400 if error else 200


@bp.post('/albums/<item_id>/cover/')
def album_cover(item_id):
    database = _database()
    query = _navigator_query()
    service = CatalogService(database)
    album = _visible_album(service, item_id, query)
    if not album or not album['is_eagle_album']:
        return {'error': '找不到目前模式與來源範圍內的圖集。'}, 404

    member_id = request.form.get('cover_item_id')
    if member_id is None:
        return {'error': '缺少封面圖片。'}, 400
    try:
        if member_id:
            folder = album['metadata']
            scope = album_content_query(folder['library_signature'], folder['folder_id'], mode=query.mode,
                                        item_type='image')
            if not service.matching_ids(scope, [member_id]):
                raise ValueError('這張圖片已不在圖集中，請選擇其他圖片。')
        selected = set_album_cover(database, item_id, member_id)
    except LookupError as exc:
        return {'error': str(exc)}, 404
    except ValueError as exc:
        return {'error': str(exc)}, 400
    if request.accept_mimetypes.best == 'application/json':
        return {'cover_item_id': selected}
    path = url_for('catalog.album_page', item_id=item_id)
    destination = safe_browse_return(request.form.get('album_url'))
    if not destination or urlsplit(destination).path != path:
        destination = url_for('catalog.album_page', item_id=item_id, mode=query.mode, source='eagle')
    if selected:
        destination = destination.split('#', 1)[0] + '#item-' + selected
    return redirect(destination, code=303)


def _navigator_redirect(service, query, album, classification_error):
    g.album_path = url_for('catalog.album_page', item_id=album['id']) if album else None
    g.album_item_id = album['id'] if album else None
    g.album_reader_url = None
    try:
        if album and query.album_reading:
            g.album_target = (str(service.database.path), query.target)
        g.navigator_target = BrowseTargetService(service.database).describe(
            query.target, album_title=album['title'] if album else None) if query.target else None
    except ValueError as exc:
        abort(400, description=str(exc))
    except LookupError:
        abort(404, description="找不到這個瀏覽入口。")
    if (query.target.startswith('collection:') and g.navigator_target['mode']
            and g.navigator_target['mode'] != query.mode):
        return redirect(url_for('catalog.collection_home', mode=query.mode, source=explicit_sources()))
    if not classification_error:
        requested_mode = request.args.get('mode')
        requested_channel = request.args.get('channel')
        if not album and ((requested_mode and requested_mode != query.mode)
                or (requested_channel and requested_channel != query.channel)):
            return redirect(_navigator_url(query, cursor=query.cursor, keep_view=True))
    context_id = request.args.get("context", "").strip()
    if context_id:
        try:
            candidate = service.get_saved_search(context_id)
            if apply_mode_preference(CatalogQuery.create(**candidate["query"])).signature() == query.signature():
                g.navigator_context = candidate
        except LookupError:
            pass
        if not getattr(g, "navigator_context", None):
            pairs = [(key, value) for key, value in request.args.items(multi=True) if key != "context"]
            return redirect(f"{getattr(g, 'album_path', None) or url_for('catalog.navigator_page')}?{urlencode(pairs)}")
    if query.sort == "random" and not query.seed:
        values = query.public_dict()
        values["seed"] = secrets.randbelow(2_147_483_646) + 1
        target = _navigator_url(CatalogQuery.create(**values), keep_view=True)
        if request.args.get("resume_scroll") == "0":
            target += "&resume_scroll=0"
        return redirect(target)
    return None


def _sidebar_fragment(section, sidebar_query, eagle_available):
    if section == 'shell':
        context = sidebar_context(_database(), sidebar_query, eagle_allowed=eagle_available, defer=True)
        return render_template('components/_workbench_sidebar.html', **context,
                               saved_searches=_navigator_saved_searches(CatalogService(_database()), sidebar_query),
                               browse_channel=sidebar_query.channel,
                               browse_channel_label=CHANNEL_LABELS.get(sidebar_query.channel, ''))
    if section not in ('counts', 'bookmarks', 'eagle', 'local'):
        abort(404)
    if section == 'counts':
        with on_demand():
            counts = library_counts(_database(), sidebar_query.sources, eagle_allowed=eagle_available,
                                    mode=sidebar_query.mode, bookmark_group=sidebar_query.bookmark_group, media=sidebar_query.channel if sidebar_query.channel in MEDIA_CHANNELS else '')
        response = jsonify(counts)
        response.cache_control.no_store = True
        return response
    context = sidebar_context(_database(), sidebar_query, eagle_allowed=eagle_available, section=section)
    if not context['workbench_sections']:
        abort(404)
    return render_template('components/_workbench_folder_section.html', section=context['workbench_sections'][0],
                           browse_channel=sidebar_query.channel, browse_channel_label=CHANNEL_LABELS.get(sidebar_query.channel, ''))


def _album_related_fragment(service, query, effective_query, album):
    back = _album_return_url()
    context = _reading_web.return_context()
    next_book = ReadingService(_database()).next_album(album['id'], context, return_to=back) if context else None
    context = _album_detail.related_context(service, album, effective_query, back, next_book)
    scope = replace(_album_detail.search_scope(effective_query), archive=effective_query.archive)
    prepare_cards(context['related'], scope, album['id'], 'album', 'album_detail_uri', ranking=ALBUM_RANKING)
    return render_template('components/_album_related_fragment.html', query=query, album_detail=context)


def _decorate_navigator_items(service, query, effective_query, payload):
    return_url = _navigator_url(query, cursor=query.cursor, keep_view=True)
    # Direct directory entries render here without a /navigator/ redirect.
    # Use the canonical query so the player inherits the collection and media scope.
    payload["items"] = visible_items(service, payload, effective_query,
                                     collection_return=return_url if request.endpoint == 'catalog.collection_entry' else None)
    _album_detail.decorate_album_originals(service, payload['items'])
    ReadingService(_database()).decorate(payload['items'])
    for item in payload["items"]:
        detail_uri = item.get("resource_detail_uri")
        if detail_uri and detail_uri.startswith("/resources/"):
            contextual_uri = f"{detail_uri}?{urlencode({'return_to': return_url})}"
            item["resource_detail_uri"] = contextual_uri
            if item.get("launch_uri") == detail_uri:
                if item["reader_uri"] == detail_uri:
                    item["reader_uri"] = contextual_uri
                item["launch_uri"] = contextual_uri
    excerpts = service.text_excerpts_for_items([
        item["id"] for item in payload["items"] if not item.get("card_description")
    ])
    for item in payload["items"]:
        item["content_excerpt"] = excerpts.get(item["id"], "")


def _album_page_context(service, query, effective_query, album, cover_album, large_inventory, classification_error):
    is_eagle_folder = query.target.startswith('eagle_folder:')
    defer_related = bool(album and large_inventory and request.method == 'GET' and request.args.get('related') != '1')
    album_return_url = _album_return_url() if is_eagle_folder else None
    album_context = _reading_web.return_context() if is_eagle_folder else None
    album_reader = (_reading_web.album_reader(effective_query, album_context, return_to=album_return_url,
                                             include_next=not defer_related)
                    if is_eagle_folder else None)
    album_context_args = {}
    fields = _classification_fields()
    if album:
        context = _album_detail.detail_context(
            service, album, effective_query, album_return_url, next_book=album_reader['next'] if album_reader else None,
            defer_related=defer_related)
        scope = replace(_album_detail.search_scope(effective_query), archive=effective_query.archive)
        prepare_cards(context.get('related', []), scope, album['id'], 'album', 'album_detail_uri', ranking=ALBUM_RANKING)
        page_count = len(album_reader['pages']) if album_reader else 0
        single_page = None
        if (page_count and request.endpoint == 'catalog.album_page' and query.sort == 'page_order'
                and not query.reverse and not request.args.get('view')
                and not request.args.get('open_viewer') and not request.args.get('focus_thumbnail')
                and not (query.q or query.tags or query.attribute or query.copy_status or query.site_domain or query.folder
                         or query.favorite or query.unviewed or query.added_from or query.added_to
                         or query.duration_min is not None or query.duration_max is not None
                         or query.archive != 'active' or query.item_type not in ('', 'image'))):
            pages = album_reader['pages']
            saved = (album_reader['progress'] or {}).get('member_id')
            selected = album_reader['resume_page'] or saved
            single_page = {'item_id': selected if selected in pages else pages[0],
                           'saved': saved, 'total': page_count}
            single_page['position'] = pages.index(single_page['item_id']) + 1
            if query.cursor:
                single_page['overview_first'] = _navigator_url(query, cursor='') + '&reader=1#album-thumbnails'
        # Opening an album should not read its first page or overwrite saved progress.
        grid_first = bool(single_page and not album_reader['resume_page'] and request.args.get('reader') != '1')
        album_context_args = {
            'album_detail': context,
            'media_gallery': True,
            'recommendation_visit': visit_context(album['id'], effective_query, 'album',
                                                  observable=bool(page_count), album_size=page_count or None),
            'album_reader_path': g.album_path,
            'album_grid_first': grid_first,
            'album_single_page': None if grid_first else single_page,
            'cover_album': cover_album,
            'album_image_sequence_url': url_for('catalog.image_sequence') + '?' + urlencode(query_pairs(effective_query)),
            **_album_detail.editor_context(fields, g.album_reader_url, classification_error),
        }
    return dict(album_context_args, classification_fields=fields, album_return_url=album_return_url,
                album_reader=album_reader, defer_related=defer_related)


def _navigator_filter_context(query, collection, view, video_browse, mixed_browse, album):
    keep_filter_view = view == 'masonry'
    reset_query = CatalogQuery.create(
        scope=query.scope, sources=query.sources, archive='active' if collection else query.archive,
        mode=query.mode, channel=query.channel, album_reading=query.album_reading,
        presentation=query.presentation, bookmark_group=query.bookmark_group,
        target=query.target if collection or query.album_reading else '',
        sort=query.sort if collection else 'page_order' if query.album_reading else 'daily',
        reverse=collection and query.sort != 'relevance' and query.reverse,
        seed=query.seed if collection else 0,
    )
    random_values = query.public_dict()
    random_values.update({"sort": "random", "seed": 0, "cursor": ""})
    daily_url = None
    if query.sort == 'daily':
        seed = (query.seed + secrets.randbelow(2_147_483_645)) % 2_147_483_646 + 1
        daily_url = _navigator_url(replace(query, seed=seed, cursor=''), keep_view=True)
    active_context = getattr(g, "navigator_context", None)
    share_url = (
        url_for(
            "catalog.navigator_saved_view", saved_search_id=active_context["id"],
            view=view if view != "grid" else None, _external=True,
        )
        if active_context else request.url_root.rstrip("/") + _navigator_url(
            CatalogQuery.create(**{**query.public_dict(), "cursor": ""}), keep_view=True,
        )
    )
    filter_chips = _gallery_filter_chips(query)
    entry = navigation.current_entry()
    gallery_heading = (
        g.navigator_target["label"] if query.album_reading else
        active_context["label"] if active_context else
        "已封存的 Chrome 書籤" if query.archive == "archived" else
        g.navigator_target["label"] if query.target else
        "、".join(query.tags) if query.tags else
        f"「{query.q}」的搜尋結果" if query.q else
        query.folder.rsplit(" / ", 1)[-1] if query.folder else
        "尚未瀏覽的最愛" if query.favorite and query.unviewed else
        "我的最愛" if query.favorite else
        "尚未瀏覽" if query.unviewed else
        entry["name"] if entry else
        CHANNEL_LABELS[query.channel] if query.channel else
        "我的收藏" if mixed_browse and query.media != 'page' else
        f"{MEDIA_LABELS[query.media]}收藏" if query.media else "全部收藏"
    )
    source_summary = "全部來源" if set(query.sources) == set(CATALOG_SOURCES) else "＋".join(
        label for key, label in SOURCE_OPTIONS if key in query.sources
    )
    show_context = bool(
        active_context or query.q or query.item_type or query.media or query.folder
        or (query.target and not query.album_reading) or query.tags or query.attribute or query.copy_status or query.site_domain
        or query.favorite or query.unviewed or query.duration_min is not None
        or query.duration_max is not None or query.added_from or query.added_to or query.archive == "archived"
    )
    applied_pairs = _navigator_query_pairs(query)
    search_excluded = {"q", "return_to", "copy_status"}
    if not video_browse:
        # The shared advanced panel submits these fields alongside the search box.
        search_excluded.update({"type", "tags", "tag_mode", "attribute", "attribute_scope", "country_mode",
                                "favorite", "unviewed", "duration_min", "duration_max"})
    if query.channel not in MEDIA_CHANNELS:
        search_excluded.add("media")
    if not query.q and query.sort in {"recently_added", "daily"}:
        search_excluded.add("seed")
        search_excluded.add("sort")  # A new search defaults to relevance.
    search_fields = [pair for pair in applied_pairs if pair[0] not in search_excluded]
    if query.album_reading:
        search_fields = [pair for pair in query_pairs(_album_detail.search_scope(query))
                         if pair[0] not in {'sort', 'limit'}]
    return dict(
        collection_type_links=[{'key':key,'label':label,'url':_quick_filter_url(query,media=key)}
                               for key,label in MEDIA_LABELS.items()] if collection and (query.presentation == 'works' or collection.get('directory')) else [],
        capture_collection_url=(url_for('catalog.collection_editor', capture='1') + '&' + urlencode(applied_pairs))
                               if not album else None,
        title=f"{album['title'] if album else gallery_heading} · Flowinone",
        gallery_heading=gallery_heading,
        gallery_home=_gallery_home(query),
        copy_status_labels=COPY_STATUS_LABELS,
        filter_chips=filter_chips,
        filter_count=len(filter_chips) + int(set(query.sources) != set(CATALOG_SOURCES)),
        source_summary=source_summary,
        current_context={
            "label": active_context["label"] if active_context else "目前條件",
            "named": bool(active_context),
            "summary": _saved_search_summary(query),
            "share_url": share_url,
            "clear_url": _navigator_url(reset_query, keep_view=keep_filter_view),
            "return_url": None,
        } if show_context else None,
        reset_url=_navigator_url(reset_query, keep_view=keep_filter_view),
        daily_url=daily_url,
        random_url=_navigator_url(CatalogQuery.create(**random_values), keep_view=keep_filter_view),
        metrics_refresh_url=url_for('catalog.refresh_website_metrics') + '?' + urlencode(applied_pairs),
        all_sources_url=_navigator_url(_with_scope(query, "all"), keep_view=keep_filter_view),
        search_fields=search_fields,
        sort_fields=[pair for pair in applied_pairs if pair[0] not in {"sort", "reverse"}]
                    + ([("shape", request.args["shape"])] if request.args.get("shape") else []),
    )


def _navigator_results(service, query, *, album=None, classification_error=None):
    fragment = request.headers.get('X-Flowinone-Fragment', '') if request.method == 'GET' else ''
    batch = fragment == 'gallery'
    if (query.target.startswith('collection:dir-') and query.sort == 'recently_added'
            and not request.args.get('sort') and not query.q):
        query = CatalogQuery.create(**{**query.public_dict(), 'sort': 'daily'})
    canonical = _navigator_redirect(service, query, album, classification_error)
    if canonical is not None:
        return canonical
    video_browse = _video_browse(query)
    album_browse = _album_browse(query)
    mixed_browse = _mixed_browse(query)
    masonry_browse = album_browse or mixed_browse
    view = browse_view(default='masonry' if masonry_browse else 'grid')
    eagle_available = is_eagle_available() if "eagle" in query.sources else True
    if "eagle" in query.sources:
        eagle_available = eagle_available and EagleLibraryService(_database()).visibility()["allowed"]
    active_sources = tuple(source for source in query.sources if source != "eagle" or eagle_available)
    values = query.public_dict()
    values["sources"] = active_sources
    effective_query = CatalogQuery.create(**values)
    collection = g.navigator_target if query.target.startswith('collection:') else None
    if collection and query.target.startswith('collection:dir-') and not batch:
        collection['directory'] = _directory_web.detail(query, active_sources)
    elif collection and not batch:
        collection['favorite_card'] = _directory_web.favorite_state(query, collection)
    sidebar_query = CatalogQuery.create(channel=query.channel, mode=query.mode, sources=query.sources) if query.album_reading else query
    if fragment.startswith('sidebar-'):
        section = fragment.removeprefix('sidebar-')
        if album or collection:
            abort(404)
        return _sidebar_fragment(section, sidebar_query, eagle_available)

    if current_app.config.get("FLOWINONE_CATALOG_SYNC_INLINE", False) and service.count() == 0:
        CatalogSyncService(_database()).sync_if_empty(effective_query.sources)
    if fragment == 'navigator-stats':
        if album or query.album_reading:
            abort(404)
        return _navigator_stats(service, query, effective_query, active_sources, collection)
    if fragment == 'album-related':
        if not album or not query.album_reading or 'eagle' not in active_sources:
            abort(404)
        return _album_related_fragment(service, query, effective_query, album)

    large_inventory = not batch and service.has_large_inventory()
    defer_stats = (not fragment and not album and large_inventory and active_sources and not query.album_reading
                   and query.sort != 'website_views' and request.args.get('stats') != '1'
                   and (not query.channel or not service.has_prepared_explore(effective_query)))
    include_stats = not (batch or defer_stats)
    prepare_page = query.channel == 'video' and _gallery_home(query) and bool(active_sources)
    try:
        with on_demand():
            payload = service.list(
                effective_query, include_facets=include_stats, include_total=include_stats,
                include_explore_choices=not query.album_reading,
                prepare_first_page=prepare_page and not (batch or defer_stats),
            ) if active_sources else {
                "items": [], "next_cursor": None, "total_estimate": 0,
                "facets": service.facets(query) if include_stats else {},
            }
    except PreferenceChanged:
        flash('偏好已更新，已回到第一批結果。', 'catalog')
        return redirect(_navigator_url(query, cursor='', keep_view=True))
    except ValueError as exc:
        abort(400, description=str(exc))
    if defer_stats:
        if not query.cursor and not payload['next_cursor']:
            payload['total_estimate'] = len(payload['items'])
        elif payload['total_estimate'] is None:
            payload['total_estimate'] = service.prepared_total(effective_query)
    if album:
        g.album_reader_url = _navigator_url(query, cursor=query.cursor, keep_view=True)
    cover_album = album if album and album['is_eagle_album'] and 'eagle' in active_sources else None
    _decorate_navigator_items(service, query, effective_query, payload)
    next_url = _navigator_url(query, cursor=payload["next_cursor"], keep_view=True) if payload["next_cursor"] else None
    if batch:
        return render_gallery_batch(
            payload=payload, next_url=next_url, query=query, view=view, collection=collection, video_browse=video_browse,
            album_browse=album_browse, mixed_browse=mixed_browse, masonry_browse=masonry_browse,
            album_index=query.channel == 'album' and not query.album_reading,
            album_detail=album, media_gallery=bool(album),
            cover_album=cover_album, item_type_labels=ITEM_TYPE_LABELS,
        )
    bookmark_source_health = _navigator_bookmark_health(query, payload) if include_stats else None
    folder_crumbs = []
    folder_parts = query.folder.split(" / ") if query.folder else []
    for depth in range(1, len(folder_parts) + 1):
        path = " / ".join(folder_parts[:depth])
        folder_crumbs.append({"name": path.rsplit(" / ", 1)[-1], "url": _quick_filter_url(query, folder=path)})
    topics, explore_rows, explore_clear_url = _navigator_extras(
        service, query, effective_query, payload, active_sources,
    ) if include_stats else ([], [], '')
    folder_children = []
    if not video_browse and not album:
        with on_demand():
            folder_children = service.folder_children(query.folder, archive=query.archive, context=query if query.channel else None)
    filters = _navigator_filter_context(query, collection, view, video_browse, mixed_browse, album)
    album_context_args = _album_page_context(
        service, query, effective_query, album, cover_album, large_inventory, classification_error,
    )
    filter_fragment = fragment == "catalog-filters" and not album
    renderer = render_album_detail if album else render_catalog_browse
    album_index = query.channel == 'album' and not query.album_reading
    return renderer(
        **album_context_args,
        filter_fragment=filter_fragment,
        **filters,
        **(sidebar_context(_database(), sidebar_query, eagle_allowed=eagle_available,
                           defer=request.args.get('folders') != '1' and large_inventory) if not collection
           and not album and not video_browse and not filter_fragment else {'workbench_nav': [], 'workbench_sections': []}),
        collection=collection,
        view=view,
        video_browse=video_browse,
        album_browse=album_browse, mixed_browse=mixed_browse,
        masonry_browse=masonry_browse,
        media_tabs=[(key, label, _quick_filter_url(query, media=key, type='', duration_min=None, duration_max=None))
                    for key, label in [('', '全部'), ('image', '圖片'), ('video', '影片'), ('album', '圖集')]]
                   if mixed_browse else [],
        album_index=album_index,
        resume_scroll=request.args.get("resume_scroll", ""),
        payload=payload,
        defer_stats=defer_stats,
        query=query,
        browse_target=g.navigator_target,
        catalog_sources=[
            {"key": source, "label": SOURCE_LABELS[source]}
            for source in CATALOG_SOURCES
        ],
        next_url=next_url,
        search_mode_links=_search_mode_links(query)
        if query.q and not payload['items'] and not query.target and not album else (),
        recent_sessions=[] if filter_fragment else _navigator_recent_sessions(service, query),
        saved_searches=_navigator_saved_searches(service, query),
        quick_filter_urls={
            "all": _quick_filter_url(query, favorite=False, unviewed=False),
            "favorites": _quick_filter_url(query, favorite=True),
            "unviewed": _quick_filter_url(query, unviewed=True),
            "toggle_favorites": _quick_filter_url(query, favorite=not query.favorite),
            "toggle_unviewed": _quick_filter_url(query, unviewed=not query.unviewed),
        },
        folder_children=[
            {**folder, "url": _quick_filter_url(query, folder=folder["path"], cursor="")}
            for folder in folder_children
        ],
        folder_crumbs=folder_crumbs,
        folder_clear_url=_quick_filter_url(query, folder=""),
        topics=topics,
        video_duration_presets=[
            {'label': label, 'active': (query.duration_min, query.duration_max) == (minimum, maximum),
             'url': _navigator_url(replace(query, duration_min=minimum, duration_max=maximum, cursor=''),
                                  keep_view=True) + '&resume_scroll=0'}
            for label, minimum, maximum in (('不限片長', None, None), ('5 分鐘內', None, 300), ('5 分鐘起', 300, None))
        ] if query.channel == 'video' else [],
        explore_rows=explore_rows,
        explore_clear_url=explore_clear_url,
        topic_clear_url=_quick_filter_url(query, tags=()),
        eagle_available=eagle_available,
        bookmark_source_health=bookmark_source_health,
        item_type_labels=ITEM_TYPE_LABELS,
        media_labels=MEDIA_LABELS,
    ), 400 if classification_error else 200


@bp.post('/navigator/metrics/refresh')
def refresh_website_metrics():
    from .web_metrics import WebMetricsService
    query = _navigator_query()
    ids = request.form.getlist('item_id')
    if not 1 <= len(ids) <= 100 or any(len(item) != 32 for item in ids):
        abort(400, description='請選擇這頁的收藏項目，最多 100 筆。')
    jobs = WebMetricsService(_database()).enqueue(ids, query, force=True)
    flash(f'已排入 {len(jobs)} 個作品的觀看次數更新。背景工作完成後請重新整理；更新失敗會保留既有數字。' if jobs
          else '這頁沒有可更新的原始作品網址。請先同步來源，或確認收藏保留了原始作品網址。', 'catalog')
    target = urlsplit(safe_browse_return(request.form.get('return_to')) or _navigator_url(query))
    pairs = [(key, value) for key, value in parse_qsl(target.query)
             if key not in {'cursor', 'context', 'resume_scroll'}]
    return redirect(urlunsplit(target._replace(query=urlencode(pairs), fragment='')))


@bp.get("/catalog/duplicate-review/")
def duplicate_review_page():
    """Review every current exact duplicate group in the Local image library."""
    review = CatalogSimilarityService(_database()).duplicate_review()
    return render_template(
        "manage.html", management="duplicates",
        title="重複圖片檢閱 · Flowinone",
        review=review,
    )


def _pending_reviews():
    """Only management pages need these counts. Never scan the source library."""
    from sqlalchemy import text
    from . import album_credit_review, media_review

    with _database().engine.connect() as conn:
        media = conn.execute(text("SELECT count(*) " + media_review.BASE +
                                  " WHERE i.is_deleted=0 AND r.decision IS NULL")).scalar_one()
        return {"media": media, "credits": album_credit_review.pending_count(conn)}


def register_catalog(app: Flask) -> None:
    app.context_processor(navigation.navigation_context)
    app.add_template_global(_pending_reviews, "pending_reviews")
    app.config.setdefault(
        "FLOWINONE_CATALOG_SYNC_INLINE", bool(app.config.get("TESTING"))
    )
    app.register_blueprint(bp)
    register_catalog_commands(app)


__all__ = ["bp", "register_catalog"]
