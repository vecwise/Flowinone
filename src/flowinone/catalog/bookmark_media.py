"""Find indexed downloads that have the same source work as a bookmark."""

import json
from collections import defaultdict

from flask import url_for
from sqlalchemy import text

from src.allinone_core.providers import PROFILE
from src.allinone_core.works import YOUTUBE_DOMAINS, work_target
from src.file_handler.item_db import local_video_source_urls
from src.flowinone.web.common import get_feature_flags
from src.flowinone.web.ui_variants import ui_href

from .album_bookmark_sources import eagle_album_sources
from .presentation import SOURCE_LABELS
from .query import CatalogQuery
from .site_domains import site_domain_from_url
from .video_bookmark_sources import eagle_video_sources
from .video_playback import video_watch_url
from .web_metrics import website_target


def _work_target(url):
    return work_target(url, fallback=website_target)


def bookmark_media_links(service, item_id, mode, *, return_to=None):
    if not item_id:
        return []
    return media_links_by_bookmark(service, [item_id], mode, return_to=return_to).get(item_id, [])


def media_links_by_bookmark(service, item_ids, mode, *, return_to=None):
    """Resolve a page of cards in one pass, with one visibility check per media type/source."""
    if not item_ids or mode == 'music':
        return {}
    _, matches = _matches(service, item_ids)
    return _visible_links(service, matches, mode, return_to)


def has_eagle_copy(service, item_id):
    # A hidden copy or a copy in another mode must still prevent duplicate writes.
    _, matches = _matches(service, [item_id], eagle_only=True)
    return bool(matches)


def bookmark_copy_statuses(service):
    """Group all indexed bookmarks using the same matches as duplicate prevention."""
    bookmarks, matches = _matches(service, None)
    copies = defaultdict(set)
    for (_, source), media in matches.items():
        for _, owners in media.values():
            copies[source].update(owners)
    eagle, local = copies['eagle'], copies['local']
    return {key: json.dumps(sorted(ids)) for key, ids in {
        'missing_eagle': bookmarks - eagle,
        'eagle': eagle,
        'local_only': local - eagle,
        'none': bookmarks - eagle - local,
    }.items()}


def _matches(service, item_ids, *, eagle_only=False):
    """Return bookmark IDs and their copies. None selects the whole index."""
    bookmarks_found = set()
    by_item = defaultdict(dict)
    by_work = defaultdict(set)
    by_metric = defaultdict(set)
    album_ids = defaultdict(set)
    video_origins = defaultdict(set)
    local_keys = defaultdict(set)
    domains = set()
    with service.database.engine.connect() as conn:
        scope = "o.catalog_item_id IN (SELECT value FROM json_each(:items)) AND" if item_ids is not None else ""
        urls = conn.execute(text(f"""
            SELECT DISTINCT o.catalog_item_id, COALESCE(NULLIF(o.original_url,''),o.detail_uri)
            FROM catalog_origins o WHERE {scope} o.stale=0
            AND (o.source_kind='bookmarks' OR (o.source_kind='resources' AND EXISTS (
                SELECT 1 FROM resource_origins r WHERE r.resource_id=o.source_key
                    AND r.source IN ('chrome_json','chrome_html')
            )))
        """), {'items': json.dumps(item_ids)})
        for ident, url in urls:
            bookmarks_found.add(ident)
            if target := _work_target(url):
                by_item[ident][url] = target
        for ident, targets in by_item.items():
            if len({target[0] for target in targets.values()}) != 1:
                continue
            key, platform, _ = next(iter(targets.values()))
            by_work[key].add(ident)
            domains.update(YOUTUBE_DOMAINS if platform == 'youtube' else (platform,))
            domains.update(filter(None, map(site_domain_from_url, targets)))
            for url in targets:
                if metric := website_target(url):
                    by_metric[metric[0]].add(ident)
            by_metric[key].add(ident)
        if not by_work:
            return bookmarks_found, {}
        for source_key, url in (() if eagle_only else local_video_source_urls()):
            if (target := _work_target(url)) and target[0] in by_work:
                local_keys[source_key].update(by_work[target[0]])
        indexes = {}
        for key, bookmarks in by_work.items():
            platform, _, gallery_id = key.partition(':')
            if platform in {PROFILE.get('photo_key'), PROFILE.get('comic_key')}:
                if platform not in indexes:
                    indexes[platform] = service.eagle_album_source_index(
                        platform, lambda site=platform: eagle_album_sources(conn, site))
                for album in indexes[platform].get(gallery_id, ()):
                    album_ids[album].update(bookmarks)
            else:
                if 'videos' not in indexes:
                    indexes['videos'] = service.eagle_video_source_index(lambda: eagle_video_sources(conn, _work_target))
                for origin in indexes['videos'].get(key, ()):
                    video_origins[origin].update(bookmarks)
        candidates = conn.execute(text('''
            SELECT i.id,i.title,i.item_type,o.id AS origin_id,o.source_kind,o.source_key,o.original_url,l.metric_key,w.source_url
            FROM catalog_items i CROSS JOIN catalog_origins o ON o.catalog_item_id=i.id
            LEFT JOIN catalog_metric_links l ON l.origin_id=o.id
            LEFT JOIN catalog_web_metrics w ON w.metric_key=l.metric_key
            WHERE i.item_type IN ('video','album') AND i.is_deleted=0 AND i.availability='available'
              AND o.stale=0 AND NULLIF(o.detail_uri,'') IS NOT NULL
              AND ((i.item_type='video' AND o.source_kind IN ('local','eagle'))
                OR (i.item_type='album' AND o.source_kind='eagle' AND o.source_key LIKE 'folder:%'))
              AND (l.metric_key IN (SELECT value FROM json_each(:metric_keys))
                OR i.id IN (SELECT value FROM json_each(:album_ids))
                OR o.id IN (SELECT value FROM json_each(:video_origins))
                OR flowinone_site_domain(o.original_url) IN (SELECT value FROM json_each(:domains))
                OR flowinone_site_domain(w.source_url) IN (SELECT value FROM json_each(:domains))
                OR (o.source_kind='local' AND COALESCE(o.original_url,'')=''
                    AND o.source_key IN (SELECT value FROM json_each(:local_keys))))
            ORDER BY i.item_type,i.title COLLATE NOCASE,o.source_kind,i.id
        '''), {'metric_keys': json.dumps(sorted(by_metric)), 'domains': json.dumps(sorted(domains)),
               'local_keys': json.dumps(sorted(local_keys)), 'album_ids': json.dumps(sorted(album_ids)),
               'video_origins': json.dumps(sorted(video_origins))}).all()

    matches = defaultdict(dict)
    for row in candidates:
        if eagle_only and row.source_kind != 'eagle':
            continue
        owners = set(by_metric.get(row.metric_key, ()))
        owners.update(album_ids.get(row.id, ()))
        owners.update(video_origins.get(row.origin_id, ()))
        if row.source_kind == 'local' and not row.original_url:
            owners.update(local_keys.get(row.source_key, ()))
        for url in {row.original_url, row.source_url}:
            if target := _work_target(url):
                owners.update(by_work.get(target[0], ()))
        if owners:
            matches[row.item_type, row.source_kind].setdefault(row.id, (row, set()))[1].update(owners)

    return bookmarks_found, matches


def _visible_links(service, matches, mode, return_to):
    links = defaultdict(list)
    for (kind, source), media in matches.items():
        if source == 'eagle' and not get_feature_flags().get('eagle'):
            continue
        scope = CatalogQuery.create(channel=kind, mode=mode, sources=(source,))
        visible = service.matching_ids(scope, list(media))
        for row, owners in media.values():
            if row.id not in visible:
                continue
            if kind == 'video':
                url = video_watch_url(row.id, mode, return_to, sources=(source,))
                label = '觀看已下載影片'
            else:
                url = ui_href(url_for('catalog.album_page', item_id=row.id, mode=mode,
                                      source=source, return_to=return_to))
                label = '瀏覽已下載相簿'
            for owner in owners:
                links[owner].append((url, label, row.title, source))
    return {ident: [{'url': url, 'source': source, 'label': f'{label} · {title}（{SOURCE_LABELS[source]}）' if len(rows) > 1 else label}
                    for url, label, title, source in rows] for ident, rows in links.items()}
