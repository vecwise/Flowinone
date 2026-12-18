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
        return dict(job_id=job_id, proof=_proof('quick-job' if quick else 'job', item_id, url, dest, job_id),
                    status=job['status'], message=job.get('error') or job.get('message'),
                    completed=job.get('completed'), total=job.get('total'), target=job.get('destination_path'))
