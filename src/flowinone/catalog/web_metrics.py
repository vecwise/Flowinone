"""Source website view counts: shared by work, never inferred from local opens."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlsplit, urlunsplit

from src.allinone_core.providers import PROFILE
from sqlalchemy import text

from src.flowinone.resource_library.canonical import normalize_resource_url
from src.flowinone.resource_library.jobs import JobQueue
from src.flowinone.resource_library.models import utc_now_text
from .bookmark_archive import origin_archive_sql

TTL = timedelta(days=7)
_MEDIA_PATH = re.compile(r'\.(?:jpe?g|png|gif|webp|avif|svg|mp4|webm|mp3|pdf)$', re.I)


def count_value(value):
    """Accept exact nonnegative counts only; missing and zero are distinct."""
    if isinstance(value, bool):
        return None
    if isinstance(value, str) and len(value) <= 26 and re.fullmatch(r'\d{1,3}(?:,\d{3})*|\d+', value.strip()):
        value = int(value.replace(',', '').strip())
    return value if isinstance(value, int) and 0 <= value <= 2**63 - 1 else None


def observation_time(value):
    try:
        parsed = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        if parsed.tzinfo is None or parsed > datetime.now(timezone.utc) + timedelta(minutes=5):
            return None
        return parsed.astimezone(timezone.utc).replace(microsecond=0).isoformat()
    except (ValueError, TypeError):
        return None


def website_target(url):
    """Canonicalize known work aliases; ignore binary/CDN URLs and credentials."""
    if not isinstance(url, str):
        return None
    try:
        parsed = urlsplit(url or '')
        if parsed.username or parsed.password or parsed.port not in (None, 80, 443):
            return None
        canonical = normalize_resource_url(url)
        parsed = urlsplit(canonical)
        host = (parsed.hostname or '').lower().removeprefix('www.')
        if _MEDIA_PATH.search(parsed.path) or host.startswith(('cdn.', 'cdni.', 'img.', 'images.')):
            return None
        if host in {'youtube.com', 'm.youtube.com', 'youtu.be'}:
            parts = parsed.path.strip('/').split('/')
            video = (parts[0] if host == 'youtu.be' else
                     parts[1] if len(parts) == 2 and parts[0] in {'shorts', 'embed', 'live'} else
                     parse_qs(parsed.query).get('v', [''])[0])
            if not re.fullmatch(r'[\w-]{11}', video, flags=re.ASCII):
                return None
            return 'youtube:' + video, 'youtube', 'https://www.youtube.com/watch?v=' + video
        if host == PROFILE.get('clip_host'):
            match = re.match(r'^/([a-zA-Z0-9]+)/(?:video|embed)(?:/|$)', parsed.path)
            if not match:
                return None
            canonical = 'https://' + host + '/' + match[1] + '/video/'
        if host == PROFILE.get('gallery_host') and (match := re.fullmatch(r'/galleries/[^/]*-(\d+)', parsed.path)):
            return PROFILE['gallery_key'] + ':' + match[1], host, canonical
        if host == PROFILE.get('account_host') and (match := re.match(r'^/videos/(\d+)(?:/|$)', parsed.path)):
            return PROFILE['account_key'] + ':' + match[1], host, canonical
        identity = urlunsplit(('https', host, parsed.path, parsed.query, '')) if host != PROFILE.get('clip_host') else canonical
        return 'url:' + hashlib.sha256(identity.encode()).hexdigest(), host, canonical
    except (ValueError, TypeError):
        return None


def annotation_snapshot(description, fallback_url=''):
    """Read the current work only, never counts from related videos or uploaders."""
    try:
        raw = json.loads(description or '{}')
    except (ValueError, TypeError):
        raw = {}
    raw = raw if isinstance(raw, dict) else {}
    work = raw.get('metadata') if isinstance(raw.get('metadata'), dict) else raw
    url = work.get('galleryUrl') or work.get('url') or fallback_url
    target = website_target(url)
    if target is None:
        return None
    stats = work.get('statistics') if isinstance(work.get('statistics'), dict) else {}
    views = count_value(stats.get('viewCount'))
    if views is None:
        views = count_value(work.get('views'))
    return target, views, observation_time(raw.get('fetchedAt') or work.get('fetchedAt'))


def bind_origin(conn, origin_id, description='', url=''):
    snapshot = annotation_snapshot(description, url)
    if snapshot is None:
        conn.execute(text('DELETE FROM catalog_metric_links WHERE origin_id=:id'), {'id': origin_id})
        return False
    (key, platform, source_url), views, observed = snapshot
    params = dict(key=key, platform=platform, url=source_url, views=views,
                  observed=observed, now=utc_now_text(), id=origin_id)
    conn.execute(text('''INSERT INTO catalog_web_metrics
        (metric_key,platform,source_url,view_count,provenance,observed_at,imported_at,status)
        VALUES(:key,:platform,:url,:views,CASE WHEN :views IS NOT NULL THEN 'eagle_snapshot' END,:observed,:now,
            CASE WHEN :views IS NULL THEN 'unknown' ELSE 'ready' END)
        ON CONFLICT(metric_key) DO UPDATE SET view_count=excluded.view_count,
            provenance=excluded.provenance,observed_at=excluded.observed_at,
            imported_at=excluded.imported_at,status='ready'
        WHERE excluded.view_count IS NOT NULL
          AND (catalog_web_metrics.view_count IS NULL OR
            (catalog_web_metrics.provenance='eagle_snapshot' AND excluded.observed_at IS NOT NULL
             AND (catalog_web_metrics.observed_at IS NULL OR excluded.observed_at>catalog_web_metrics.observed_at)))'''), params)
    conn.execute(text('''INSERT INTO catalog_metric_links VALUES(:id,:key)
        ON CONFLICT(origin_id) DO UPDATE SET metric_key=excluded.metric_key
        WHERE catalog_metric_links.metric_key IS NOT excluded.metric_key'''), params)
    return views is not None


def bind_album(conn, album_id):
    """A folder inherits a work count only when every member refers to that work."""
    origin = conn.execute(text("SELECT id FROM catalog_origins WHERE catalog_item_id=:id AND source_kind='eagle' AND source_key LIKE 'folder:%'"), {'id': album_id}).scalar()
    if not origin:
        return
    key = conn.execute(text('''SELECT MIN(l.metric_key) FROM catalog_album_members am
        LEFT JOIN catalog_origins o ON o.catalog_item_id=am.member_id AND o.source_kind='eagle' AND o.stale=0
        LEFT JOIN catalog_metric_links l ON l.origin_id=o.id
        WHERE am.album_id=:id HAVING COUNT(*)>0 AND COUNT(*)=COUNT(l.metric_key)
            AND COUNT(DISTINCT l.metric_key)=1'''), {'id': album_id}).scalar()
    if key:
        conn.execute(text('''INSERT INTO catalog_metric_links VALUES(:id,:key)
            ON CONFLICT(origin_id) DO UPDATE SET metric_key=excluded.metric_key
            WHERE catalog_metric_links.metric_key IS NOT excluded.metric_key'''), {'id': origin, 'key': key})
    else:
        conn.execute(text('DELETE FROM catalog_metric_links WHERE origin_id=:id'), {'id': origin})


def metric_selection(query, eagle_allowed=True):
    from .query import CATALOG_SOURCES
    sources = [s for s in query.sources if s in CATALOG_SOURCES and (s != 'eagle' or eagle_allowed)]
    # Sources are validated CatalogQuery enum values, never arbitrary SQL input.
    source_sql = ','.join("'" + s + "'" for s in sources) or "''"
    return f"o.stale=0 AND o.source_kind IN ({source_sql}) AND {origin_archive_sql('o', query.archive)}"


def sort_expression(query, eagle_allowed=True):
    return f'''COALESCE((SELECT MAX(m.view_count) FROM catalog_origins o
        JOIN catalog_metric_links l ON l.origin_id=o.id
        JOIN catalog_web_metrics m ON m.metric_key=l.metric_key
        WHERE o.catalog_item_id=i.id AND {metric_selection(query, eagle_allowed)}),-1)'''


def decorate_metrics(conn, items, query, eagle_allowed=True):
    if not items:
        return items
    params = {f'metric_item_{n}': item['id'] for n, item in enumerate(items)}
    marks = ','.join(':' + key for key in params)
    rows = conn.execute(text(f'''SELECT o.catalog_item_id,m.* FROM catalog_origins o
        JOIN catalog_metric_links l ON l.origin_id=o.id
        JOIN catalog_web_metrics m ON m.metric_key=l.metric_key
        WHERE o.catalog_item_id IN ({marks}) AND {metric_selection(query, eagle_allowed)}
        ORDER BY COALESCE(m.view_count,-1) DESC,m.metric_key'''), params).mappings()
    selected = {}
    for row in rows:
        selected.setdefault(row['catalog_item_id'], dict(row))
    for item in items:
        item['website_metrics'] = selected.get(item['id'])
    return items


class WebMetricsService:
    def __init__(self, database):
        self.database = database

    def import_saved(self):
        """Backfill locally saved annotations without contacting Eagle or websites."""
        with self.database.engine.connect() as conn:
            rows = conn.execute(text('''SELECT o.id,o.original_url,
                COALESCE(mi.raw_description,i.description,'') AS description
                FROM catalog_origins o JOIN catalog_items i ON i.id=o.catalog_item_id
                LEFT JOIN catalog_metadata_inputs mi ON mi.catalog_item_id=i.id AND mi.source='eagle:'||o.source_key
                WHERE o.stale=0 AND i.is_deleted=0 AND o.source_key NOT LIKE 'folder:%' ''' )).mappings().all()
        snapshots = 0
        for start in range(0, len(rows), 500):
            with self.database.write_transaction() as conn:
                for row in rows[start:start + 500]:
                    snapshots += bind_origin(conn, row['id'], row['description'], row['original_url'])
        with self.database.write_transaction() as conn:
            for album in conn.execute(text('SELECT DISTINCT album_id FROM catalog_album_members')).scalars().all():
                bind_album(conn, album)
            works = conn.execute(text('SELECT COUNT(*) FROM catalog_web_metrics WHERE view_count IS NOT NULL')).scalar()
        return {'origins_scanned': len(rows), 'snapshots': snapshots, 'works_with_views': works}

    def enqueue(self, item_ids, query, *, force=False):
        from .browse import CatalogService
        catalog = CatalogService(self.database)
        allowed = catalog.matching_ids(query, list(dict.fromkeys(item_ids))[:100])
        with self.database.engine.connect() as conn:
            items = decorate_metrics(conn, [{'id': item} for item in allowed], query, catalog._eagle_allowed())
        jobs, seen = [], set()
        cutoff = (datetime.now(timezone.utc) - TTL).isoformat()
        for item in items:
            metric = item.get('website_metrics')
            if not metric or metric['metric_key'] in seen:
                continue
            seen.add(metric['metric_key'])
            freshness = metric['attempted_at'] or metric['observed_at']
            if not force and freshness and freshness > cutoff:
                continue
            jobs.append(JobQueue(self.database).queue('catalog_web_metrics', resource_id=None,
                payload={'metric_key': metric['metric_key']},
                input_hash=hashlib.sha256(metric['metric_key'].encode()).hexdigest(), force=True))
        return jobs

    def refresh(self, key, *, fetcher=None):
        from .web_metrics_fetch import fetch_views
        with self.database.engine.connect() as conn:
            metric = conn.execute(text('SELECT * FROM catalog_web_metrics WHERE metric_key=:key'), {'key': key}).mappings().first()
            active = conn.execute(text('''SELECT 1 FROM catalog_metric_links l JOIN catalog_origins o ON o.id=l.origin_id
                JOIN catalog_items i ON i.id=o.catalog_item_id
                WHERE l.metric_key=:key AND o.stale=0 AND i.is_deleted=0 LIMIT 1'''), {'key': key}).scalar()
        if not metric or not active:
            return
        now = utc_now_text()
        try:
            views, provenance = (fetcher or fetch_views)(metric['source_url'])
            views = count_value(views)
        except Exception as exc:
            with self.database.write_transaction() as conn:
                conn.execute(text("UPDATE catalog_web_metrics SET status='error',attempted_at=:now,error_message=:error WHERE metric_key=:key"),
                             {'key': key, 'now': now, 'error': str(exc)[:500]})
            raise
        with self.database.write_transaction() as conn:
            if views is None:
                conn.execute(text("UPDATE catalog_web_metrics SET status='unsupported',attempted_at=:now,error_message=NULL WHERE metric_key=:key"), {'key': key, 'now': now})
            else:
                conn.execute(text('''UPDATE catalog_web_metrics SET view_count=:views,provenance=:source,
                    observed_at=:now,attempted_at=:now,status='ready',error_message=NULL WHERE metric_key=:key'''),
                    {'key': key, 'views': views, 'source': provenance, 'now': now})
