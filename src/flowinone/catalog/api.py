"""Catalog JSON endpoints; route names and response contracts stay stable."""

from __future__ import annotations

import json
from urllib.parse import parse_qs, urlsplit

from flask import abort, current_app, redirect, request, url_for

from src.file_handler import (
    AccessDenied, ExternalServiceError, FolderNotFound, MediaNotFound,
    get_eagle_image_details, get_eagle_video_details, get_image_details, get_video_details,
)

from src.flowinone.resource_library.canonical import hash_text
from src.flowinone.resource_library.jobs import JobQueue
from src.flowinone.web.api import api_error, parse_json, parse_query, validated_json
from src.flowinone.web.common import path_is_within_roots
from src.flowinone.web.browse_modes import apply_mode_preference, current_mode
from src.flowinone.web.browse_sources import current_sources
from src.flowinone.web.schemas import (
    CatalogEventRequest, CatalogFacetsOutput, CatalogItemOutput, CatalogItemsOutput,
    CatalogListOutput, CatalogListQuery, CatalogSessionOutput, CatalogSessionRequest,
    CatalogSearchSuggestionsQuery, CatalogSearchSuggestionsOutput,
    CatalogSessionsOutput, SavedCatalogSearchDeleteOutput, SavedCatalogSearchesOutput,
    SavedCatalogSearchOutput, SavedCatalogSearchRequest, SavedSearchLimitQuery,
    CatalogSyncOutput, CatalogSyncJobEnvelope, CatalogSyncRequest, CatalogSyncStatusOutput,
    CatalogSimilarityJobEnvelope, CatalogSimilarityRebuildRequest, CatalogSimilarityStatusOutput,
    DuplicateCanonicalSelectionOutput, DuplicateCanonicalSelectionRequest, DuplicateRevealOutput,
    DuplicateReviewOutput, CatalogWatchSettingsRequest, CatalogWatchStatusOutput,
    PersonLinkRequest, PersonNameRequest, PersonOutput, RelationsRebuildOutput,
    RelatedLimitQuery, SimilarImageQuery, SimilarImagesOutput, SessionLimitQuery,
    EmptyRequest, EaglePrimaryRequest, EagleCleanupRequest, EagleLibraryStatusOutput,
    EagleCleanupPreviewOutput, EagleCleanupOutput,
)

from . import http
from .artifacts import PersonService
from .browse import CatalogService
from . import career_recommendations
from .discovery import DiscoveryService
from .http import bp, _database
from .query import CATALOG_SOURCES, CatalogQuery
from .query_params import query_from_params
from .preferences import PreferenceService, PreferenceChanged
from src.flowinone.web.schemas import PreferenceFeedbackRequest, PreferenceFeedbackOutput
from .presentation import visible_items
from .similarity import CatalogSimilarityService
from .sync import CatalogSyncService
from .watch import CatalogSourceWatcher
from .eagle_library import EagleLibraryService, EagleLibraryError
from .targets import BrowseTargetService
from .bookmark_archive import BookmarkArchiveService
from src.flowinone.web.schemas import BookmarkArchiveRequest


@bp.get('/api/workbench/local-folders')
def workbench_local_children():
    from .folders import local_root, local_reference
    from .workbench import source_folder_trees, local_load_url
    from .blueprint import _navigator_url, _navigator_query
    sources = current_sources()
    if 'local' not in sources:
        return api_error('目前未選取本機來源。', 403)
    try:
        root, path = local_reference(f"{request.args.get('root', '')}:{request.args.get('path', '')}")
    except ValueError as exc:
        return api_error(str(exc), 400)
    base = local_root(root)
    directory = (base / path).resolve() if base else None
    if directory is None or not directory.is_relative_to(base) or not directory.is_dir():
        return api_error('本機資料夾目前無法使用。', 404)
    query = _navigator_query()
    if query.archive == 'archived':
        return {'nodes': []}
    local, _, _ = source_folder_trees(_database(), query, eagle_allowed=False)
    indexed = {}
    def collect(nodes):
        for node in nodes:
            indexed[node['key']] = node
            collect(node['children'])
    collect(local)
    try:
        children = sorted((child for child in directory.iterdir() if not child.name.startswith('.')
                           and not child.is_symlink() and child.is_dir()), key=lambda child:child.name.casefold())
    except OSError:
        return api_error('無法讀取本機資料夾。', 404)
    def decorate(node):
        values = query.public_dict()
        values.update(target=node['key'],folder='',cursor='')
        node.update(url=_navigator_url(CatalogQuery.create(**values)), active=query.target==node['key'], expanded=False,
                    display_path=' / '.join([base.name, *node['path'].split('/')]),
                    search=node['path'].casefold(), load_url=local_load_url(query,root,node['path']))
        for child in node['children']:
            decorate(child)
        node['expanded'] = node['active'] or any(child['expanded'] for child in node['children'])
        return node
    nodes = []
    for child in children:
        relative = child.relative_to(base).as_posix()
        key = f'local_folder:{root}:{relative}'
        node = indexed.get(key) or {'key':key,'name':child.name,'path':relative,'root':root,'count':0,'children':[]}
        if query.channel and not node['count']:
            continue
        nodes.append(decorate(node))
    return {'nodes':nodes}


@bp.post("/api/catalog/items/<item_id>/bookmark-archive")
def api_bookmark_archive(item_id: str):
    payload = parse_json(BookmarkArchiveRequest)
    try:
        return BookmarkArchiveService(_database()).set_archived(item_id, payload.archived)
    except LookupError as exc:
        return api_error(str(exc), 404)


@bp.get("/api/catalog/eagle/library")
def api_eagle_library():
    service = EagleLibraryService(_database())
    result = service.startup_status() if request.args.get("startup") else service.status()
    return validated_json(result, EagleLibraryStatusOutput)


@bp.post("/api/catalog/eagle/primary")
def api_eagle_primary():
    payload = parse_json(EaglePrimaryRequest)
    service = EagleLibraryService(_database())
    try:
        service.pin(payload.identity)
        service.queue_sync()
        return validated_json(service.status(), EagleLibraryStatusOutput)
    except (EagleLibraryError, ExternalServiceError) as exc:
        return api_error(str(exc), 409)


@bp.post("/api/catalog/eagle/cleanup/preview")
def api_eagle_cleanup_preview():
    parse_json(EmptyRequest)
    try:
        return validated_json(EagleLibraryService(_database()).preview_cleanup(), EagleCleanupPreviewOutput)
    except (EagleLibraryError, ExternalServiceError) as exc:
        return api_error(str(exc), 409)


@bp.post("/api/catalog/eagle/cleanup")
def api_eagle_cleanup():
    payload = parse_json(EagleCleanupRequest)
    try:
        return validated_json(EagleLibraryService(_database()).cleanup(payload.token), EagleCleanupOutput)
    except (EagleLibraryError, ExternalServiceError) as exc:
        return api_error(str(exc), 409)


@bp.get("/api/catalog/items")
def api_items():
    try:
        return validated_json(
            CatalogService(_database()).list(_validated_api_query()),
            CatalogListOutput,
        )
    except PreferenceChanged as exc:
        return api_error(str(exc), 409)
    except ValueError as exc:
        return api_error(str(exc), 400)


@bp.get('/api/catalog/image-sequence')
def image_sequence():
    try:
        query = _validated_api_query()
        return {'ids': CatalogService(_database()).image_sequence(query), 'scope': query.signature()}
    except ValueError as exc:
        return api_error(str(exc), 400)


@bp.get('/api/catalog/search-suggestions')
def api_search_suggestions():
    from .search_suggestions import suggestions

    params = parse_query(CatalogSearchSuggestionsQuery, list_fields=('source', 'tags', 'attribute'))
    try:
        query = _catalog_query_from_params(params)
        values = suggestions(CatalogService(_database()), query, params.field, params.prefix)
        return validated_json({'suggestions': values}, CatalogSearchSuggestionsOutput)
    except ValueError as exc:
        return api_error(str(exc), 400)


@bp.get("/api/catalog/items/<item_id>")
def api_item(item_id: str):
    try:
        service = CatalogService(_database())
        item = service.get(item_id)
        context = _preview_query()
        visibility = CatalogQuery.create(sources=context.sources, archive=context.archive, mode=context.mode,
                                         channel=context.channel, media=context.media,
                                         album_reading=context.album_reading, target=context.target if context.album_reading else '')
        if item_id not in service.matching_ids(visibility, [item_id]):
            return api_error("Catalog item is outside selected sources", 404)
        visible = visible_items(service, {"items": [item]}, context)
        item["browse_targets"] = BrowseTargetService(_database()).for_item(
            item_id, sources=context.sources, eagle_allowed=service._eagle_allowed(), context=context,
        )
        if visible and visible[0]["item_type"] == "video" and visible[0].get("launch_source") in {"local", "eagle"}:
            visible[0]["playback_uri"] = visible[0]["media_uri"]
        preview = visible[0] if visible else item
        if preview.get('launch_source') in {'bookmarks', 'resources'}:
            from .bookmark_media import bookmark_media_links
            preview['bookmark_media_links'] = bookmark_media_links(service, item_id, context.mode)
        from .topic_collection_web import topic_cards
        if preview.get('media_category') in {'image', 'video', 'album'}:
            preview['topic_collections'] = topic_cards(service, item_id, context,
                                                      include_parent=preview['media_category'] == 'image')
        return validated_json(
            preview, CatalogItemOutput
        )
    except LookupError:
        return api_error("Catalog item not found", 404)
    except ValueError as exc:
        return api_error(str(exc), 400)


@bp.get("/catalog/items/<item_id>/video")
def catalog_video_playback(item_id: str):
    """Resolve one Catalog video to its source-owned, range-capable stream."""
    return _catalog_media_content(item_id, "video")


@bp.get("/catalog/items/<item_id>/image")
def catalog_image_content(item_id: str):
    """Resolve original images on demand, without source calls for every card."""
    return _catalog_media_content(item_id, "image")


@bp.get('/view/<item_id>/')
def image_reader(item_id):
    """Resolve the catalog identity before entering the existing source viewer."""
    service = CatalogService(_database())
    try:
        item = service.get(item_id)
    except LookupError:
        abort(404)
    if item['item_type'] != 'image' or item['hidden']:
        abort(404)
    origins = service.get_origins_for_items([item_id]).get(item_id, {})
    source = request.args.get('source', next((s for s in ('local', 'eagle') if s in origins), None))
    origin = origins.get(source)
    if not origin:
        abort(404)
    if source == 'eagle':
        from src.flowinone.web.eagle import view_eagle_image
        return view_eagle_image(origin['source_key'])
    if source == 'local':
        from src.flowinone.web.media import _render_local_detail
        root = parse_qs(urlsplit(origin['detail_uri'] or '').query).get('src', ['external'])[0]
        if root in {'internal', 'external'} and origin['source_path']:
            return _render_local_detail(origin['source_path'], 'image', source=root)
    abort(404)


def _catalog_media_content(item_id: str, kind: str):
    source = request.args.get("source")
    if source not in {"local", "eagle"}:
        abort(404)
    service = CatalogService(_database())
    try:
        item = service.get(item_id)
    except LookupError:
        abort(404)
    if item["item_type"] != kind:
        abort(404)
    origin = service.get_origin(item_id, source)
    if not origin:
        abort(404)
    try:
        if source == "eagle":
            loader = get_eagle_video_details if kind == "video" else get_eagle_image_details
            _, detail = loader(origin["source_key"])
        else:
            path = origin.get("source_path") or ""
            selected = parse_qs(urlsplit(origin.get("detail_uri") or "").query).get("src", ["external"])[0]
            if selected not in {"internal", "external"}:
                abort(404)
            loader = get_video_details if kind == "video" else get_image_details
            try:
                _, detail = loader(path, selected)
            except MediaNotFound:
                _, detail = loader(path, "external" if selected == "internal" else "internal")
    except (AccessDenied, FolderNotFound, MediaNotFound, ExternalServiceError):
        abort(404)
    return redirect(detail.source_url)


@bp.get("/api/catalog/facets")
def api_facets():
    return validated_json(
        CatalogService(_database()).facets(_validated_api_query()),
        CatalogFacetsOutput,
    )


def _validated_api_query() -> CatalogQuery:
    query = parse_query(CatalogListQuery, list_fields=("source", "tags", "attribute"))
    return _catalog_query_from_params(query)


def _catalog_query_from_params(query: CatalogListQuery) -> CatalogQuery:
    return apply_mode_preference(query_from_params(
        query.model_dump(), restrict_sources=False, legacy_bookmark=False))


@bp.post('/api/catalog/items/<item_id>/preference')
def api_preference(item_id):
    payload = parse_json(PreferenceFeedbackRequest)
    context = _preview_query()
    if context.mode != payload.mode:
        return api_error('模式已切換，請重新整理後再標記偏好。', 409)
    try:
        return validated_json(PreferenceService(_database()).set_feedback(
            item_id, payload.mode, payload.value, context=context), PreferenceFeedbackOutput)
    except LookupError as exc:
        return api_error(str(exc), 404)


@bp.post("/api/catalog/items/<item_id>/events")
def api_event(item_id: str):
    payload = parse_json(CatalogEventRequest)
    try:
        return validated_json(
            CatalogService(_database()).record_event(
                item_id,
                payload.event_type,
                value=payload.event_value,
                session_id=payload.session_id,
                metadata=payload.metadata,
            ),
            CatalogItemOutput,
        )
    except LookupError:
        return api_error("Catalog item not found", 404)
    except ValueError as exc:
        return api_error(str(exc), 400)


@bp.get("/api/catalog/items/<item_id>/related")
def api_related(item_id: str):
    query = parse_query(RelatedLimitQuery, list_fields=("source", "tags", "attribute"))
    context = _catalog_query_from_params(query)
    service = CatalogService(_database())
    if query.surface == 'career-preview':
        if context.target != career_recommendations.TARGET or context.mode != 'general' or context.album_reading:
            return api_error('目前條件不支援履歷與求職推薦。', 400)
        related, scope = career_recommendations.related_resources(service, item_id, context, limit=query.limit)
        items = visible_items(service, {'items': related}, scope)
        return validated_json({'items': items}, CatalogItemsOutput)
    try:
        related, context = DiscoveryService(_database()).related_items_with_scope(item_id, limit=query.limit, context=context)
    except LookupError:
        return api_error("Catalog item not found", 404)
    items = visible_items(service, {"items": related}, context)
    if context.sources == ("bookmarks",):
        items = [item for item in items if item["launch_source"] == "bookmarks"]
    return validated_json({"items": items}, CatalogItemsOutput)


@bp.post('/api/catalog/career-recommendation-feedback')
def api_career_recommendation_feedback():
    payload = parse_json(career_recommendations.CareerFeedbackRequest)
    if current_mode() != 'general':
        return api_error('模式已切換，請重新開啟預覽。', 409)
    try:
        career_recommendations.save_feedback(_database(), payload.token, payload.feedback)
    except ValueError as exc:
        return api_error(str(exc), 400)
    except LookupError as exc:
        return api_error(str(exc), 404)
    return '', 204


def _preview_query() -> CatalogQuery:
    return apply_mode_preference(CatalogQuery.create(scope="all", sources=current_sources(),
        channel=request.args.get('channel'), album_reading=request.args.get('album_reading'), target=request.args.get('target'),
        mode=request.args.get('mode'), folder=request.args.get("folder"), bookmark_group=request.args.get("bookmark_group"), archive=request.args.get("archive")))


@bp.get('/api/catalog/items/<item_id>/explore')
def api_explore(item_id):
    from .explore import explore
    try:
        payload = explore(CatalogService(_database()), _preview_query(), item_id,
                          request.args.get('kind'), request.args.get('selected', ''),
                          request.args.get('include') == '1')
    except LookupError:
        return api_error('目前瀏覽範圍找不到此項目，請重新選擇。', 404)
    except ImportError:
        return api_error('請安裝本機搜尋所需的 numpy。', 503)
    except ValueError as exc:
        return api_error(str(exc), 400)
    return payload, 200, {'Cache-Control': 'private, no-store'}


@bp.route('/api/catalog/items/<item_id>/explore-analysis', methods=['GET', 'POST'])
def api_explore_analysis(item_id):
    from .explore import analysis_target
    db = _database()
    queue = JobQueue(db)
    if request.method == 'GET':
        job = queue.get(request.args.get('job', ''))
        if not job or job['job_type'] != 'catalog_explore' or job['payload']['item_id'] != item_id:
            return api_error('找不到分析工作。', 404)
        return {'status': job['status']}, 200, {'Cache-Control': 'no-store'}
    parse_json(EmptyRequest)
    try:
        query = _preview_query()
        target = analysis_target(db, query.mode, query.sources, item_id, request.args.get('kind'))
    except LookupError:
        return api_error('找不到可分析的作品。', 404)
    job = queue.queue('catalog_explore', resource_id=None, payload=target, force=True, priority=25)
    return {'job': job['id']}, 202


@bp.get("/api/catalog/items/<item_id>/similar-images")
def api_similar_images(item_id: str):
    query = parse_query(SimilarImageQuery, list_fields=('source',))
    service = CatalogService(_database())
    try:
        context = _preview_query()
        payload = CatalogSimilarityService(_database()).similar_images(
            item_id, limit=query.limit, max_distance=query.max_distance
        )
    except LookupError:
        return api_error("Catalog item not found", 404)
    except ValueError as exc:
        return api_error(str(exc), 400)
    matching = service.matching_ids(context, [item["id"] for item in payload["items"]])
    payload["items"] = [item for item in payload["items"] if item["id"] in matching]
    payload["items"] = visible_items(
        service,
        payload,
        context,
    )
    if context.channel:
        from src.flowinone.web.detail_recommendations import with_browse_return
        for item in payload['items']:
            item['launch_uri'] = with_browse_return(item['launch_uri'] or '#')
    return validated_json(payload, SimilarImagesOutput)


@bp.get("/api/catalog/duplicate-review")
def api_duplicate_review():
    return validated_json(
        CatalogSimilarityService(_database()).duplicate_review(),
        DuplicateReviewOutput,
    )


@bp.post("/api/catalog/duplicate-review/canonical")
def api_choose_duplicate_canonical():
    payload = parse_json(DuplicateCanonicalSelectionRequest)
    try:
        selected = CatalogSimilarityService(_database()).choose_duplicate_canonical(
            payload.content_hash, payload.canonical_item_id
        )
    except LookupError:
        return api_error("Duplicate group not found", 404)
    except ValueError as exc:
        return api_error(str(exc), 400)
    return validated_json(selected, DuplicateCanonicalSelectionOutput)


@bp.post("/api/catalog/duplicate-review/items/<item_id>/reveal")
def api_reveal_duplicate_item(item_id: str):
    try:
        path = CatalogSimilarityService(_database()).duplicate_review_path(item_id)
    except LookupError:
        return api_error("Duplicate review item not found", 404)
    except FileNotFoundError:
        return api_error("Local source file not found", 404)
    try:
        path = path.resolve(strict=True)
    except OSError:
        return api_error("Local source file not found", 404)
    if not path.is_file() or not path_is_within_roots(
        str(path), http._duplicate_review_roots()
    ):
        return api_error("Local source path is outside configured media roots", 403)
    try:
        http._reveal_duplicate_path(path)
    except OSError as exc:
        current_app.logger.warning("Could not reveal duplicate item %s: %s", item_id, exc)
        return api_error("Could not reveal Local source file", 500)
    return validated_json(
        {"item_id": item_id, "revealed": True}, DuplicateRevealOutput
    )


@bp.post("/api/catalog/relations/rebuild")
def api_rebuild_relations():
    return validated_json(
        DiscoveryService(_database()).rebuild_item_relations(),
        RelationsRebuildOutput,
    )


@bp.get("/api/catalog/sessions")
def api_sessions():
    query = parse_query(SessionLimitQuery)
    return validated_json(
        {
            "items": CatalogService(_database()).recent_sessions(
                query.limit
            )
        },
        CatalogSessionsOutput,
    )


@bp.post("/api/catalog/sessions")
def api_session_create():
    payload = _session_payload(parse_json(CatalogSessionRequest))
    return validated_json(
        CatalogService(_database()).save_session(payload), CatalogSessionOutput, 201
    )


@bp.patch("/api/catalog/sessions/<session_id>")
def api_session_update(session_id: str):
    payload = _session_payload(parse_json(CatalogSessionRequest))
    try:
        return validated_json(
            CatalogService(_database()).save_session(payload, session_id),
            CatalogSessionOutput,
        )
    except LookupError:
        return api_error("session_not_found", 404)


def _session_payload(payload: CatalogSessionRequest) -> dict:
    values = payload.model_dump(exclude_none=True)
    query = values["query"]
    if query.get("type") and not query.get("item_type"):
        query["item_type"] = query["type"]
    query.pop("type", None)
    query.pop("view", None)
    return values


def _saved_search_payload(payload: SavedCatalogSearchRequest) -> dict:
    query = payload.query.model_dump()
    if query.get("type") and not query.get("item_type"):
        query["item_type"] = query["type"]
    query.pop("type", None)
    query.pop("view", None)
    return {
        "label": payload.label,
        "query": query,
        "pinned": payload.pinned,
    }


@bp.get("/api/catalog/saved-searches")
def api_saved_searches():
    query = parse_query(SavedSearchLimitQuery)
    return validated_json(
        {"items": CatalogService(_database()).list_saved_searches(query.limit)},
        SavedCatalogSearchesOutput,
    )


@bp.post("/api/catalog/saved-searches")
def api_saved_search_create():
    payload = _saved_search_payload(parse_json(SavedCatalogSearchRequest))
    try:
        saved = CatalogService(_database()).save_search(**payload)
    except ValueError as exc:
        return api_error(str(exc), 400)
    return validated_json(saved, SavedCatalogSearchOutput, 201)


@bp.delete("/api/catalog/saved-searches/<saved_search_id>")
def api_saved_search_delete(saved_search_id: str):
    try:
        CatalogService(_database()).delete_saved_search(saved_search_id)
    except LookupError:
        return api_error("saved_search_not_found", 404)
    return validated_json({"id": saved_search_id}, SavedCatalogSearchDeleteOutput)


@bp.post("/api/people")
def api_person_create():
    payload = parse_json(PersonNameRequest)
    return validated_json(
        PersonService(_database()).create(payload.display_name), PersonOutput, 201
    )


@bp.patch("/api/people/<person_id>")
def api_person_rename(person_id: str):
    payload = parse_json(PersonNameRequest)
    try:
        return validated_json(
            PersonService(_database()).rename(person_id, payload.display_name),
            PersonOutput,
        )
    except LookupError:
        return api_error("person_not_found", 404)
    except ValueError as exc:
        return api_error(str(exc), 400)


@bp.post("/api/people/<person_id>/items/<item_id>")
def api_person_link(person_id: str, item_id: str):
    payload = parse_json(PersonLinkRequest)
    try:
        PersonService(_database()).link(
            person_id, item_id, confidence=payload.confidence, source="user"
        )
        return "", 204
    except Exception as exc:
        return api_error(str(exc), 400)


@bp.post("/api/catalog/sync")
def api_sync():
    payload = parse_json(CatalogSyncRequest)
    if 'eagle' in payload.sources:
        service = EagleLibraryService(_database())
        if set(payload.sources) == {'eagle'} and service.primary() and not service.visibility()['allowed']:
            return api_error('目前 Eagle 不是主要庫或無法連線；已暫停同步，請切回主要庫。', 409)
    if not current_app.config.get("FLOWINONE_CATALOG_SYNC_INLINE", False):
        selected_sources = [
            source for source in CATALOG_SOURCES if source in payload.sources
        ]
        job_payload = {
            "sources": selected_sources,
            "full_rescan": payload.full_rescan,
        }
        if payload.refresh_local_index:
            job_payload["refresh_local_index"] = True
        job = JobQueue(_database()).queue(
            "catalog_sync",
            resource_id=None,
            payload=job_payload,
            input_hash=hash_text(
                json.dumps(job_payload, ensure_ascii=False, sort_keys=True)
            )[:16],
            priority=5,
            force=True,
        )
        return validated_json({"job": job}, CatalogSyncJobEnvelope, 202)
    return validated_json(
        CatalogSyncService(_database()).refresh_sources(
            payload.sources, full_rescan=payload.full_rescan,
            refresh_local_index=payload.refresh_local_index,
        ),
        CatalogSyncOutput,
    )


@bp.get("/api/catalog/sync/jobs/<job_id>")
def api_sync_job(job_id: str):
    job = JobQueue(_database()).get(job_id)
    if job is None or job.get("job_type") != "catalog_sync":
        return api_error("catalog_sync_job_not_found", 404)
    return validated_json({"job": job}, CatalogSyncJobEnvelope)


@bp.get("/api/catalog/sync/status")
def api_sync_status():
    """Expose per-source live retry progress to Navigator polling."""
    return validated_json(
        {"sources": CatalogService(_database()).sync_status(),
         "active_jobs": JobQueue(_database()).list_active("catalog_sync")},
        CatalogSyncStatusOutput,
    )


@bp.get("/api/catalog/watch")
def api_catalog_watch_status():
    return validated_json(
        CatalogSourceWatcher(_database()).status(),
        CatalogWatchStatusOutput,
    )


@bp.post("/api/catalog/watch")
def api_catalog_watch_update():
    payload = parse_json(CatalogWatchSettingsRequest)
    return validated_json(
        CatalogSourceWatcher(_database()).set_enabled(payload.enabled),
        CatalogWatchStatusOutput,
    )


@bp.get("/api/catalog/similarity/status")
def api_catalog_similarity_status():
    return validated_json(
        CatalogSimilarityService(_database()).status(),
        CatalogSimilarityStatusOutput,
    )


@bp.post("/api/catalog/similarity/rebuild")
def api_catalog_similarity_rebuild():
    payload = parse_json(CatalogSimilarityRebuildRequest)
    job_payload = {"limit": payload.limit, "force": payload.force}
    job = JobQueue(_database()).queue(
        "catalog_similarity",
        resource_id=None,
        payload=job_payload,
        input_hash=hash_text(
            json.dumps(job_payload, ensure_ascii=False, sort_keys=True)
        )[:16],
        priority=25,
        force=True,
    )
    return validated_json({"job": job}, CatalogSimilarityJobEnvelope, 202)


@bp.post('/api/catalog/items/<item_id>/download')
def api_bookmark_download(item_id):
    from .bookmark_downloads import DownloadAction, DownloadError, download
    data = parse_json(DownloadAction)
    try:
        return download(_database(), item_id, data)
    except LookupError:
        return api_error('找不到唯一且有效的 Chrome 書籤來源。', 404)
    except DownloadError as exc:
        return api_error(str(exc), 409)


@bp.post('/api/catalog/bookmark-media')
def api_bookmark_media():
    from .bookmark_downloads import BookmarkLookup
    from .bookmark_media import media_links_by_bookmark
    data = parse_json(BookmarkLookup)
    return {'links': media_links_by_bookmark(CatalogService(_database()), data.item_ids, data.mode)}


@bp.post('/api/catalog/downloads')
def api_downloads():
    from .bookmark_downloads import DownloadError, DownloadList, download_list
    data = parse_json(DownloadList)
    try:
        return download_list(_database(), data)
    except DownloadError as exc:
        return api_error(str(exc), 409)
