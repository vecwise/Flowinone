"""Local downloader adapter. Only current catalog bookmarks may be submitted."""
from hashlib import sha256
import hmac
import json
import re
from typing import Literal
from urllib.parse import urlencode, urlsplit

import requests
from flask import current_app
from pydantic import Field
from sqlalchemy import text

from src.allinone_core.providers import PROFILE
from src.allinone_core.sites import ROUTES
from src.allinone_core.works import work_target
from src.file_handler.models import ExternalServiceError
from src.flowinone.web.api import ApiInput


class BookmarkLookup(ApiInput):
    item_ids: list[str] = Field(min_length=1, max_length=100)
    mode: Literal['music', 'general', 'nsfw']


class DownloadAction(ApiInput):
    action: Literal['quick', 'preview', 'enqueue', 'status', 'cancel', 'retry']
    destination: Literal['eagle', 'local']
    batch: bool = False
    proof: str = Field(default='', max_length=64)
    job_id: str = Field(default='', pattern=r'^(?:[0-9a-f]{32})?$')


class DownloadError(RuntimeError):
    pass


def reserved_bookmark(url):
    try:
        host = (urlsplit(url).hostname or '').rstrip('.').lower()
    except ValueError:
        return True
    return any(host == domain or host.endswith('.' + domain)
               for domain in PROFILE.get('comic_hosts', ()))


def bookmark_url(database, item_id):
    with database.engine.connect() as conn:
        urls = conn.execute(text("""
            SELECT DISTINCT COALESCE(NULLIF(o.original_url,''),o.detail_uri), i.media_category
            FROM catalog_origins o JOIN catalog_items i ON i.id=o.catalog_item_id
            WHERE i.id=:item AND i.is_deleted=0 AND o.stale=0 AND o.source_kind='bookmarks'
        """), {'item': item_id}).all()
    if len(urls) != 1:
        raise LookupError
    url, category = urls[0]
    if not url or re.search(r'[\s<>\\"]', url):
        raise LookupError
    try:
        parsed = urlsplit(url)
        if parsed.scheme in {'http', 'https'} and parsed.hostname and parsed.username is None:
            return url, category
    except ValueError:
        pass
    raise LookupError


def _call(session, path, payload=None, *, write=False):
    headers = {}
    if write:
        token = _call(session, 'config').get('token')
        if not isinstance(token, str) or not token:
            raise DownloadError('下載器未提供操作權杖，請重新啟動下載器。')
        headers['X-Downloader-Token'] = token
    try:
        response = session.request('GET' if payload is None else 'POST',
                                   'http://127.0.0.1:8765/api/' + path, json=payload,
                                   headers=headers, timeout=(2, 10), allow_redirects=False)
        result = response.json()
    except (requests.RequestException, ValueError) as exc:
        raise DownloadError('下載器未回應，請開啟「啟動下載器.command」後重試。') from exc
    if not isinstance(result, dict):
        raise DownloadError('下載器回應格式錯誤。')
    if response.status_code != 200:
        detail = result.get('detail')
        raise DownloadError(detail if isinstance(detail, str) else '下載器無法處理這次操作。')
    return result


def _proof(*values):
    key = current_app.secret_key
    return hmac.new(key.encode() if isinstance(key, str) else key,
                    json.dumps(values).encode(), sha256).hexdigest()


def _check(proof, expected):
    if not hmac.compare_digest(proof.encode(), expected.encode()):
        raise DownloadError('來源、目的地或服務已變更，請重新預覽。')


def _target(session, destination):
    system = _call(session, 'system')
    if not system.get('worker_running'):
        raise DownloadError('下載器背景工作未啟動。')
    if destination == 'local':
        path = system.get('local_root')
    else:
        path = system.get('eagle_library') if system.get('eagle_connected') else None
    if not isinstance(path, str) or not path:
        raise DownloadError('請先開啟 Eagle 及目標資料庫，或改選本機資料夾。')
    return path


def _require_primary(database, target):
    from . import eagle_library

    library = eagle_library.EagleLibraryService(database)
    try:
        live = eagle_library.get_eagle_catalog_source(force=True)
        library.require_source(live, require_pin=True)
    except (eagle_library.EagleLibraryError, ExternalServiceError) as exc:
        raise DownloadError('請先確認 Eagle 已開啟並固定主要庫。') from exc
    if live.get('path') != target:
        raise DownloadError('下載器的目的地與 Eagle 主要庫不符。')


def _quick_job(database, session, item_id, category, item, target):
    from .bookmark_media import has_eagle_copy
    from .browse import CatalogService

    if (item.get('destination') != 'eagle' or not item.get('source_key') or not item.get('url')
            or item.get('kind') not in {'video': {'video'}, 'album': {'images', 'manga'}}[category]):
        raise DownloadError('下載器判定的媒體類型與書籤不符，請使用進階下載。')
    _require_primary(database, target)
    if has_eagle_copy(CatalogService(database), item_id):
        raise DownloadError('Eagle 已收錄此作品，已略過下載。')

    # The downloader can deliberately re-import successful jobs. Never do that
    # from a shortcut while the catalog is still catching up.
    history = _call(session, 'jobs?' + urlencode({'search': item['url'], 'limit': 100})).get('jobs')
    if not isinstance(history, list) or not all(isinstance(job, dict) for job in history):
        raise DownloadError('無法核對下載紀錄。')
    for job in history:
        if (job.get('source_key') == item['source_key'] and job.get('destination') == 'eagle'
                and job.get('destination_path') == target):
            if job.get('status') == 'succeeded':
                raise DownloadError('已有完成紀錄，請先同步 Eagle。要重新下載請用進階下載。')
            if job.get('status') in {'queued', 'running', 'cancel_requested'}:
                return job
    return None


def download(database, item_id, data):
    url, category = bookmark_url(database, item_id)
    dest = data.destination
    quick = data.action == 'quick'
    if quick and (dest != 'eagle' or category not in {'album', 'video'}):
        raise DownloadError('快速下載僅適用於圖集或影片書籤。')
    if data.action not in {'status', 'cancel'} and reserved_bookmark(url):
        raise DownloadError('此來源保留給獨立資料庫。')
    with requests.Session() as session:
        session.trust_env = False
        if data.action in {'quick', 'preview', 'enqueue'}:
            body = {'text': url, 'destination': dest}
            items = _call(session, 'preview', body).get('items')
            if not isinstance(items, list) or len(items) != 1 or not isinstance(items[0], dict):
                raise DownloadError('請選擇一筆有效的書籤網址。')
            item = items[0]
            if not item.get('supported'):
                raise DownloadError('不支援此書籤。' + str(item.get('reason', '')))
            if item.get('route') in {'manga:wnacg', 'manga:' + PROFILE.get('comic_key', '')}:
                raise DownloadError('此來源保留給獨立資料庫。')
            target = _target(session, dest)
            proof = _proof('preview', item_id, url, dest, target, item.get('source_key'))
            if data.action == 'preview':
                spec = ROUTES.get(item.get('route'))
                target_work = work_target(url)
                return {'proof': proof, 'target': target, 'site': item.get('site'), 'url': url,
                        'work_key': item.get('work_key') or (target_work[0] if target_work else None),
                        'capabilities': item.get('capabilities') or (spec.capabilities() if spec else {})}
            job = None
            if quick:
                job = _quick_job(database, session, item_id, category, item, target)
            else:
                _check(data.proof, proof)
            if job is None:
                body['expected_eagle_library' if dest == 'eagle' else 'local_root'] = target
                body['origin'] = 'flowinone-batch' if data.batch else 'flowinone'
                jobs = _call(session, 'jobs', body, write=True).get('jobs')
                if not isinstance(jobs, list) or len(jobs) != 1 or not isinstance(jobs[0], dict):
                    raise DownloadError('無法確認排程，請查看下載器。')
                job = jobs[0]
            if job.get('destination') != dest or job.get('destination_path') != target:
                raise DownloadError('排程目的地不符，請查看下載器。')
        else:
            if not data.job_id:
                raise DownloadError('缺少任務編號。')
            # Preserve the shortcut's stronger library guard across status, cancellation and retry.
            quick = hmac.compare_digest(data.proof.encode(), _proof('quick-job', item_id, url, dest, data.job_id).encode())
            if not quick:
                _check(data.proof, _proof('job', item_id, url, dest, data.job_id))
            path = 'jobs/' + data.job_id
            job = _call(session, path)
            if job.get('destination') != dest or job.get('id') != data.job_id:
                raise DownloadError('下載任務不符。')
            if data.action == 'retry' and _target(session, dest) != job.get('destination_path'):
                raise DownloadError('請先切回原本的下載目的地。')
            if quick and data.action == 'retry':
                _require_primary(database, job['destination_path'])
            if data.action != 'status':
                job = _call(session, path + '/' + data.action, {}, write=True)
        job_id = job.get('id')
        if not isinstance(job_id, str) or not re.fullmatch('[0-9a-f]{32}', job_id) or not job.get('status'):
            raise DownloadError('無法確認任務，請查看下載器。')
        if data.action in {'quick', 'enqueue'}:
            _remember(database, job_id, item_id, url, quick)
        if job['status'] == 'succeeded' and dest == 'eagle':
            sync_completed(database, [job])
        return dict(job_id=job_id, proof=_proof('quick-job' if quick else 'job', item_id, url, dest, job_id),
                    status=job['status'], message=job.get('error') or job.get('message'),
                    completed=job.get('completed'), total=job.get('total'), target=job.get('destination_path'))


class DownloadList(ApiInput):
    mode: Literal['music', 'general', 'nsfw']
    view: Literal['pending', 'active', 'history', 'watch']
    job_ids: list[str] = Field(default_factory=list, max_length=100)
    item_ids: list[str] = Field(default_factory=list, max_length=2000)
    offset: int = Field(default=0, ge=0)


def _remember(database, job_id, item_id, url, quick):
    from src.flowinone.identifiers import utc_now_text
    # Canonicalization can change the submitted URL. Bind to the original
    # bookmark without storing either the URL or a reusable capability.
    with database.write_transaction() as conn:
        conn.execute(text("""
            INSERT OR IGNORE INTO runtime_state(component,heartbeat_at,metadata_json)
            VALUES(:key,:now,:data)
        """), dict(key='download.' + job_id, now=utc_now_text(), data=json.dumps(
            dict(item=item_id, digest=sha256(url.encode()).hexdigest(), quick=quick))))


def _receipts(database, jobs):
    with database.engine.connect() as conn:
        rows = conn.execute(text("""
            SELECT component,metadata_json FROM runtime_state
            WHERE component IN (SELECT 'download.' || value FROM json_each(:ids))
        """), dict(ids=json.dumps([job['id'] for job in jobs])))
        return {key.split('.', 1)[1]: json.loads(raw) for key, raw in rows}


def sync_completed(database, jobs):
    from .eagle_library import EagleLibraryService
    library = EagleLibraryService(database)
    primary = library.primary()
    if not primary or not primary.get('path'):
        return
    receipts = _receipts(database, jobs)
    keys = ['download.' + job['id'] for job in jobs
            if job['id'] in receipts and not receipts[job['id']].get('synced')
            and job.get('destination_path') == primary['path']]
    if keys:
        library.queue_sync(after_write=True)
        with database.write_transaction() as conn:
            conn.execute(text("""
                UPDATE runtime_state SET metadata_json=json_set(metadata_json,'$.synced',1)
                WHERE component IN (SELECT value FROM json_each(:keys))
            """), dict(keys=json.dumps(keys)))


def download_list(database, data):
    from .browse import CatalogService
    from .query import CatalogQuery
    pending = data.view == 'pending'
    jobs, more, paused = [], None, False
    if not pending:
        with requests.Session() as session:
            session.trust_env = False
            query = dict(view=data.view, limit=100, offset=data.offset)
            if data.view == 'watch':
                if not data.job_ids or any(not re.fullmatch('[a-f0-9]{32}', key) for key in data.job_ids):
                    raise DownloadError('下載任務編號無效。')
                query.update(view='all', ids=','.join(data.job_ids))
            result = _call(session, 'jobs?' + urlencode(query))
        jobs = result.get('jobs')
        if not isinstance(jobs, list) or not all(isinstance(job, dict) for job in jobs):
            raise DownloadError('無法核對下載紀錄。')
        paused = bool(result.get('scheduler', {}).get('paused'))
        if jobs and data.offset + len(jobs) < result.get('matching_count', 0):
            more = data.offset + len(jobs)
        # Older services ignore view. Apply it here as well.
        active = {'running', 'queued', 'cancel_requested'}
        if data.view == 'watch':
            jobs = [job for job in jobs if job.get('id') in data.job_ids]
        else:
            jobs = [job for job in jobs if (job.get('status') in active) == (data.view == 'active')]
        jobs = [job for job in jobs if isinstance(job.get('id'), str)
                and re.fullmatch('[0-9a-f]{32}', job['id']) and not job.get('archived')
                and job.get('destination') in {'local', 'eagle'}]
        if not jobs:
            return dict(items=[], more=more, paused=paused)
    receipts = {} if pending else _receipts(database, jobs)
    ids = data.item_ids if pending else [r['item'] for r in receipts.values()]
    urls = [job.get('url') for job in jobs if job['id'] not in receipts]
    with database.engine.connect() as conn:
        rows = conn.execute(text("""
            SELECT i.id,i.title,COALESCE(NULLIF(o.original_url,''),o.detail_uri) AS url
            FROM catalog_items i JOIN catalog_origins o ON o.catalog_item_id=i.id
            WHERE i.is_deleted=0 AND o.stale=0 AND o.source_kind='bookmarks'
            AND (i.id IN (SELECT value FROM json_each(:ids))
                 OR COALESCE(NULLIF(o.original_url,''),o.detail_uri) IN (SELECT value FROM json_each(:urls)))
        """), dict(ids=json.dumps(ids), urls=json.dumps(urls))).all()
    scope = CatalogQuery.create(mode=data.mode, sources=('bookmarks',))
    visible = CatalogService(database).matching_ids(scope, [row.id for row in rows])
    by_id = {row.id: row for row in rows if row.id in visible}
    if pending:
        return dict(items=[dict(id=i, title=by_id[i].title) for i in ids if i in by_id])
    by_url = {row.url: row for row in by_id.values()}
    items, completed = [], []
    for job in jobs:
        key, dest = job['id'], job['destination']
        receipt = receipts.get(key)
        row = by_id.get(receipt['item']) if receipt else by_url.get(job.get('url'))
        if not row or (receipt and sha256(row.url.encode()).hexdigest() != receipt['digest']):
            continue
        quick = receipt['quick'] if receipt else dest == 'eagle'
        items.append(dict(id=row.id, title=row.title, dest=dest, job_id=key,
                          proof=_proof('quick-job' if quick else 'job', row.id, row.url, dest, key),
                          status=job['status'], completed=job.get('completed'), total=job.get('total'),
                          stage=job.get('stage'), message=job.get('error') or job.get('message')))
        if dest == 'eagle' and job['status'] == 'succeeded':
            completed.append(job)
    if completed:
        sync_completed(database, completed)
    return dict(items=items, more=more, paused=paused)
