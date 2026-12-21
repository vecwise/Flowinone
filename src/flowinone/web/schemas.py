"""Pydantic contracts for every Flowinone ``/api/*`` JSON surface."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field, RootModel, StrictBool, StrictFloat, StrictInt, StrictStr, field_validator

from .api import ApiInput, ApiOutput, ApiQuery
from src.flowinone.catalog.channels import BrowseChannel
from src.flowinone.catalog.site_domains import site_domain_filter


CatalogSource = Literal["local", "eagle", "bookmarks", "resources"]


def _validate_browse_target(value):
    if value:
        from src.flowinone.catalog.targets import BrowseTarget
        return BrowseTarget.parse(value).key
    return value


def _validate_attributes(value):
    from src.flowinone.catalog.classification import parse_attributes
    parse_attributes(value)
    return value


class EmptyRequest(ApiInput):
    pass


class PreferenceFeedbackRequest(ApiInput):
    mode: Literal['music', 'nsfw', 'general']
    value: Literal['like', 'dislike', 'none']


class PreferenceFeedbackOutput(ApiOutput):
    item_id: str
    mode: Literal['music', 'nsfw', 'general']
    value: Literal['like', 'dislike', 'none']
    profile: dict[str, Any]


class EaglePrimaryRequest(ApiInput):
    identity: StrictStr = Field(min_length=1, max_length=4096)


class EagleCleanupRequest(ApiInput):
    token: StrictStr = Field(min_length=64, max_length=64)


class EagleLibraryStatusOutput(ApiOutput):
    primary: dict[str, Any] | None
    current: dict[str, Any] | None
    state: Literal['active', 'different', 'unconfigured', 'unavailable']
    allowed: bool


class EagleCleanupPreviewOutput(ApiOutput):
    library: dict[str, Any]
    live_count: int
    count: int
    sample: list[dict[str, str]]
    token: str


class EagleCleanupOutput(ApiOutput):
    deleted_origins: int
    deleted_items: int
    backup_path: str | None


class ResourceCreateRequest(ApiInput):
    url: StrictStr = Field(min_length=1, max_length=4096)
    title: StrictStr = Field(default="", max_length=500)
    enqueue: StrictBool = True


class ResourcePatchRequest(ApiInput):
    title: StrictStr | None = Field(default=None, min_length=1, max_length=500)
    availability: Literal["unknown", "available", "dead", "blocked", "auth_required"] | None = None


class ResourceTagsRequest(ApiInput):
    tags: list[StrictStr] = Field(max_length=100)


class EnrichmentRequest(ApiInput):
    include_ai: StrictBool = False
    force: StrictBool = False


class ResourceSearchRequest(ApiInput):
    q: StrictStr = Field(default="", max_length=300)
    query: StrictStr = Field(default="", max_length=300)
    source_type: list[StrictStr] | StrictStr = []
    tag: StrictStr = Field(default="", max_length=160)
    domain: StrictStr = Field(default="", max_length=255)
    page: StrictInt = Field(default=1, ge=1)
    per_page: StrictInt = Field(default=30, ge=1, le=100)


class BookmarkThumbnailEnqueueRequest(ApiInput):
    ids: list[StrictStr] = Field(max_length=200)
    force: StrictBool = False
    priority: StrictInt | None = None


class BookmarkThumbnailRetryRequest(ApiInput):
    scope: Literal['page', 'all'] = 'page'
    ids: list[StrictStr] = Field(default_factory=list, max_length=10000)


class CatalogEventRequest(ApiInput):
    event_type: Literal["open", "view", "favorite", "unfavorite", "hide", "unhide"]
    event_value: StrictFloat | StrictInt | None = None
    session_id: StrictStr | None = Field(default=None, max_length=64)
    metadata: dict[str, Any] | None = None


class BookmarkArchiveRequest(ApiInput):
    archived: StrictBool


class CatalogQueryInput(ApiInput):
    presentation: Literal['', 'works'] = ''
    channel: BrowseChannel = ''
    album_reading: StrictBool = False
    mode: Literal['', 'music', 'nsfw', 'general'] = ''
    archive: Literal["active", "archived"] = "active"
    target: StrictStr | None = Field(default=None, max_length=1000)
    _valid_target = field_validator("target")(_validate_browse_target)
    media: Literal["", "video", "image", "album", "page"] | None = None
    q: StrictStr = Field(default="", max_length=300)
    scope: Literal["all", "gallery", "resources"] = "all"
    sources: list[CatalogSource] = list(CatalogSource.__args__)
    type: StrictStr | None = Field(default=None, max_length=40)
    item_type: StrictStr | None = Field(default=None, max_length=40)
    bookmark_group: StrictStr = Field(default="", max_length=500)
    folder: StrictStr | None = Field(default=None, max_length=500)
    tags: list[StrictStr] = []
    copy_status: Literal['', 'missing_eagle', 'eagle', 'local_only', 'none'] = ''
    site_domain: StrictStr = Field(default='', max_length=254)
    _valid_site_domain = field_validator('site_domain')(site_domain_filter)
    attribute: list[StrictStr] = Field(default=[], max_length=40)
    attribute_scope: Literal['effective', 'members'] = 'effective'
    country_mode: Literal['any', 'all'] | None = None
    _valid_attributes = field_validator('attribute')(_validate_attributes)
    tag_mode: Literal["any", "all"] = "any"
    favorite: StrictBool = False
    unviewed: StrictBool = False
    duration_min: StrictFloat | StrictInt | None = None
    duration_max: StrictFloat | StrictInt | None = None
    added_from: StrictStr | None = Field(default=None, max_length=40)
    added_to: StrictStr | None = Field(default=None, max_length=40)
    sort: StrictStr = Field(default="recently_added", max_length=40)
    reverse: StrictBool = False
    seed: StrictInt | None = Field(default=None, ge=0)
    view: StrictStr | None = Field(default=None, max_length=20)
    limit: StrictInt = Field(default=48, ge=1, le=100)
    cursor: StrictStr | None = Field(default=None, max_length=500)


class CatalogSessionRequest(ApiInput):
    query: CatalogQueryInput
    focused_item_id: StrictStr | None = Field(default=None, max_length=64)
    cursor: StrictStr | None = Field(default=None, max_length=500)
    scroll_position: StrictInt = Field(default=0, ge=0)
    status: Literal["active", "closed"] = "active"


class SavedCatalogSearchRequest(ApiInput):
    label: StrictStr = Field(min_length=1, max_length=80)
    query: CatalogQueryInput
    pinned: StrictBool = True


class PersonNameRequest(ApiInput):
    display_name: StrictStr = Field(default="", max_length=200)


class PersonLinkRequest(ApiInput):
    confidence: StrictFloat | StrictInt | None = Field(default=None, ge=0, le=1)


class CatalogSyncRequest(ApiInput):
    refresh_local_index: StrictBool = False
    sources: list[CatalogSource] = Field(default=list(CatalogSource.__args__), min_length=1)
    full_rescan: StrictBool = False


class CatalogWatchSettingsRequest(ApiInput):
    enabled: StrictBool


class CatalogSimilarityRebuildRequest(ApiInput):
    force: StrictBool = False
    limit: StrictInt = Field(default=20_000, ge=1, le=50_000)


class DuplicateCanonicalSelectionRequest(ApiInput):
    content_hash: StrictStr = Field(min_length=8, max_length=72)
    canonical_item_id: StrictStr = Field(min_length=1, max_length=64)


class ChromeImportFormRequest(ApiInput):
    format: Literal["json", "html", "htm"] | None = None


class BookmarkThumbnailStatusQuery(ApiQuery):
    ids: str = Field(default="", max_length=13000)


class EagleStreamQuery(ApiQuery):
    offset: int = Field(default=0, ge=0)
    limit: int = Field(default=30, ge=1, le=60)


class ResourceListQuery(ApiQuery):
    q: str = Field(default="", max_length=300)
    query: str = Field(default="", max_length=300)
    source_type: list[str] = []
    tag: str = Field(default="", max_length=160)
    domain: str = Field(default="", max_length=255)
    page: int = Field(default=1, ge=1)
    per_page: int = Field(default=30, ge=1, le=100)


class ResourceTagDeleteQuery(ApiQuery):
    source: str = Field(default="user", min_length=1, max_length=40)


class ResourceVersionLimitQuery(ApiQuery):
    limit: int = Field(default=30, ge=1, le=100)


class ResourceVersionCompareQuery(ApiQuery):
    from_version: str = Field(alias="from", min_length=1, max_length=64)
    to_version: str = Field(alias="to", min_length=1, max_length=64)


class LimitQuery(ApiQuery):
    limit: int = Field(default=8, ge=1, le=100)


class ResourceSimilarQuery(LimitQuery):
    mode: Literal['', 'music', 'nsfw', 'general'] = ''
    source: list[CatalogSource] = []


class SimilarImageQuery(ApiQuery):
    limit: int = Field(default=12, ge=1, le=40)
    max_distance: int = Field(default=8, ge=0, le=32)
    channel: BrowseChannel = ''
    mode: Literal['', 'music', 'nsfw', 'general'] = ''
    source: list[CatalogSource] = []
    return_to: str = Field(default='', max_length=4000)


class SessionLimitQuery(ApiQuery):
    limit: int = Field(default=3, ge=1, le=20)


class SavedSearchLimitQuery(ApiQuery):
    limit: int = Field(default=12, ge=1, le=50)


class CatalogListQuery(ApiQuery):
    presentation: Literal['', 'works'] = ''
    channel: BrowseChannel = ''
    album_reading: bool = False
    mode: Literal['', 'music', 'nsfw', 'general'] = ''
    archive: Literal["active", "archived"] = "active"
    target: str = Field(default="", max_length=1000)
    _valid_target = field_validator("target")(_validate_browse_target)
    media: Literal["", "video", "image", "album", "page"] = ""
    q: str = Field(default="", max_length=300)
    scope: Literal["all", "gallery", "resources"] = "all"
    source: list[CatalogSource] = []
    type: str = Field(default="", max_length=40)
    bookmark_group: str = Field(default="", max_length=500)
    folder: str = Field(default="", max_length=500)
    tags: list[str] = []
    copy_status: Literal['', 'missing_eagle', 'eagle', 'local_only', 'none'] = ''
    site_domain: str = Field(default='', max_length=254)
    _valid_site_domain = field_validator('site_domain')(site_domain_filter)
    attribute: list[str] = Field(default=[], max_length=40)
    attribute_scope: Literal['effective', 'members'] = 'effective'
    country_mode: Literal['any', 'all'] | None = None
    _valid_attributes = field_validator('attribute')(_validate_attributes)
    tag_mode: Literal["any", "all"] = "any"
    favorite: bool = False
    unviewed: bool = False
    duration_min: float | None = None
    duration_max: float | None = None
    added_from: str = Field(default="", max_length=40)
    added_to: str = Field(default="", max_length=40)
    sort: Literal[
        "newest",
        "daily",
        "recently_added",
        "relevance",
        "title",
        "random",
        "most_viewed",
        "recently_viewed",
        "favorites",
        "page_order",
        "website_views",
        "personalized",
    ] | None = None
    reverse: bool = False
    seed: int = Field(default=0, ge=0)
    limit: int = Field(default=48, ge=1, le=100)
    cursor: str = Field(default="", max_length=500)


class RelatedLimitQuery(CatalogListQuery):
    limit: int = Field(default=18, ge=1, le=100)
    surface: Literal['career-preview'] | None = None


class CatalogSearchSuggestionsQuery(CatalogListQuery):
    field: Literal['tag', 'country', 'person']
    prefix: str = Field(default='', max_length=300)


class CatalogSearchSuggestionsOutput(ApiOutput):
    suggestions: list[str]


class ResourceOutput(ApiOutput):
    id: str
    title: str
    canonical_url: str
    detail_url: str | None = None
    tag_names: list[str] = []


class ResourceContentVersionOutput(ApiOutput):
    id: str
    content_type: str
    content_hash: str | None = None
    byte_size: int | None = None
    extractor_name: str | None = None
    extractor_version: str | None = None
    created_at: str
    is_current: bool


class ResourceVersionsOutput(ApiOutput):
    items: list[ResourceContentVersionOutput]


class ResourceVersionDiffOutput(ApiOutput):
    from_version: ResourceContentVersionOutput
    to_version: ResourceContentVersionOutput
    changed: bool
    similarity_percent: int = Field(ge=0, le=100)
    added_lines: int = Field(ge=0)
    removed_lines: int = Field(ge=0)
    change_blocks: int = Field(ge=0)
    diff: str
    truncated: bool


class ImportSummaryOutput(ApiOutput):
    created: int = 0
    duplicates: int = 0
    skipped: int = 0
    conflicts: int = 0
    failed: int = 0
    jobs_queued: int = 0
    errors: list[dict[str, Any]] = []


class ResourceCreateOutput(ApiOutput):
    resource: ResourceOutput
    import_summary: ImportSummaryOutput = Field(alias="import")


class ResourceListOutput(ApiOutput):
    items: list[ResourceOutput]
    total: int
    page: int | None = None
    per_page: int | None = None


class JobOutput(ApiOutput):
    id: str
    job_type: str
    status: str


class JobsOutput(ApiOutput):
    jobs: list[JobOutput]


class ResourceItemsOutput(ApiOutput):
    items: list[ResourceOutput]


class ThumbnailStatusOutput(ApiOutput):
    id: str
    status: str
    thumbnail_url: str | None = None
    provider: str | None = None
    error: str | None = None
    title: str | None = None
    image_version: str | None = None


class ThumbnailStatusesOutput(ApiOutput):
    items: list[ThumbnailStatusOutput]


class ThumbnailEnqueueOutput(ThumbnailStatusesOutput):
    queued: list[str]


class EagleStreamItemOutput(ApiOutput):
    id: str
    name: str | None = None
    thumbnail_route: str | None = None
    detail_url: str
    media_type: str | None = None
    ext: str | None = None


class EagleStreamOutput(ApiOutput):
    items: list[EagleStreamItemOutput]
    nextOffset: int


class CatalogBrowseTargetOutput(ApiOutput):
    kind: Literal["tag", "person", "eagle_folder"]
    target: str
    label: str
    url: str


class BookmarkMediaLinkOutput(ApiOutput):
    source: str
    url: str
    label: str


class CatalogItemOutput(ApiOutput):
    id: str
    title: str
    item_type: str
    tags: list[str] = []
    sources: list[str] = []
    match_reason: dict[str, str] | None = None
    playback_uri: str | None = None
    bookmark_media_links: list[BookmarkMediaLinkOutput] | None = None
    topic_collections: list[dict[str, str]] | None = None
    browse_targets: list[CatalogBrowseTargetOutput] = []
    website_metrics: dict[str, Any] | None = None
    preference: dict[str, Any] | None = None


class CatalogFacetsOutput(ApiOutput):
    sources: dict[str, int]
    types: dict[str, int]
    tags: list[dict[str, Any]]
    sync: dict[str, dict[str, Any]]


class CatalogListOutput(ApiOutput):
    items: list[CatalogItemOutput]
    next_cursor: str | None
    total_estimate: int
    query: dict[str, Any]
    facets: CatalogFacetsOutput
    website_metrics_known: int | None = None
    preference_profile: dict[str, Any] | None = None


class CatalogItemsOutput(ApiOutput):
    items: list[CatalogItemOutput]


class RelationsRebuildOutput(ApiOutput):
    items: int
    relations: int


class CatalogSessionOutput(ApiOutput):
    id: str
    query: dict[str, Any]
    focused_item_id: str | None = None
    cursor: str | None = None
    scroll_position: int
    status: str


class CatalogSessionsOutput(ApiOutput):
    items: list[CatalogSessionOutput]


class SavedCatalogSearchOutput(ApiOutput):
    id: str
    label: str
    query: dict[str, Any]
    pinned: bool
    created_at: str
    updated_at: str
    last_used_at: str | None = None


class SavedCatalogSearchesOutput(ApiOutput):
    items: list[SavedCatalogSearchOutput]


class SavedCatalogSearchDeleteOutput(ApiOutput):
    id: str


class PersonOutput(ApiOutput):
    id: str
    display_name: str | None = None
    status: str


class SyncStateOutput(ApiOutput):
    status: str
    error: str | None = None


class CatalogSyncOutput(RootModel[dict[str, SyncStateOutput]]):
    pass


class CatalogSyncJobOutput(ApiOutput):
    id: str
    job_type: Literal["catalog_sync"]
    status: str
    error_message: str | None = None


class CatalogSyncStatusOutput(ApiOutput):
    sources: dict[str, SyncStateOutput]
    active_jobs: list[CatalogSyncJobOutput] = Field(default_factory=list)


class CatalogSyncJobEnvelope(ApiOutput):
    job: CatalogSyncJobOutput


class CatalogWatchSourceOutput(ApiOutput):
    state: str | None = None
    error: str | None = None
    observed_at: str | None = None
    changed_at: str | None = None
    queued_at: str | None = None
    job_id: str | None = None
    job_status: str | None = None


class CatalogWatchStatusOutput(ApiOutput):
    enabled: bool
    chrome_only: bool
    local_detection: Literal["events", "polling"]
    poll_interval_seconds: int
    debounce_seconds: int
    last_checked_at: str | None = None
    sources: dict[str, CatalogWatchSourceOutput]


class CatalogSimilarityJobOutput(ApiOutput):
    id: str
    job_type: Literal["catalog_similarity"]
    status: str
    error_message: str | None = None


class CatalogSimilarityJobEnvelope(ApiOutput):
    job: CatalogSimilarityJobOutput


class CatalogSimilarityStatusOutput(ApiOutput):
    algorithm: str
    analyzed_items: int
    duplicate_groups: int
    duplicate_items: int
    job: CatalogSimilarityJobOutput | None = None


class SimilarImageItemOutput(CatalogItemOutput):
    launch_source: str | None = None
    launch_source_label: str | None = None
    launch_uri: str | None = None
    thumbnail_ref: str | None = None
    target_blank: bool = False
    match_type: Literal["duplicate", "visual"]
    distance: int = Field(ge=0, le=64)
    similarity_percent: int = Field(ge=0, le=100)


class SimilarImagesOutput(ApiOutput):
    analyzed: bool
    items: list[SimilarImageItemOutput]


class DuplicateReviewItemOutput(ApiOutput):
    id: str
    title: str
    thumbnail_ref: str | None = None
    open_uri: str | None = None
    local_path: str | None = None


class DuplicateReviewGroupOutput(ApiOutput):
    content_hash: str
    canonical_item_id: str
    items: list[DuplicateReviewItemOutput]


class DuplicateReviewOutput(ApiOutput):
    analyzed_items: int
    duplicate_groups: int
    duplicate_items: int
    groups: list[DuplicateReviewGroupOutput]


class DuplicateCanonicalSelectionOutput(ApiOutput):
    content_hash: str
    canonical_item_id: str


class DuplicateRevealOutput(ApiOutput):
    item_id: str
    revealed: bool
