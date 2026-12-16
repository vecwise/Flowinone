"""Local downloader adapter. Only current catalog bookmarks may be submitted."""
from hashlib import sha256
import hmac
import json
import re
from typing import Literal
from urllib.parse import urlsplit

import requests
from flask import current_app
from pydantic import Field
from sqlalchemy import text

from src.allinone_core.sites import ROUTES
from src.allinone_core.works import work_target
from src.flowinone.web.api import ApiInput


class BookmarkLookup(ApiInput):
    item_ids: list[str] = Field(min_length=1, max_length=100)
    mode: Literal['music', 'general', 'nsfw']


class DownloadAction(ApiInput):
    action: Literal['preview', 'enqueue', 'status', 'cancel', 'retry']
    destination: Literal['eagle', 'local']
    proof: str = Field(default='', max_length=64)
    job_id: str = Field(default='', pattern=r'^(?:[0-9a-f]{32})?$')


class DownloadError(RuntimeError):
    pass


def bookmark_url(database, item_id):
    with database.engine.connect() as conn:
        urls = conn.execute(text("""
            SELECT DISTINCT COALESCE(NULLIF(o.original_url,''),o.detail_uri)
            FROM catalog_origins o JOIN catalog_items i ON i.id=o.catalog_item_id
            WHERE i.id=:item AND i.is_deleted=0 AND o.stale=0 AND o.source_kind='bookmarks'
        """), {'item': item_id}).scalars().all()
    if len(urls) != 1 or not urls[0] or re.search(r'[\s<>\\"]', urls[0]):
        raise LookupError
    try:
        parsed = urlsplit(urls[0])
        if parsed.scheme in {'http', 'https'} and parsed.hostname and parsed.username is None:
            return urls[0]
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


def download(database, item_id, data):
    url = bookmark_url(database, item_id)
    dest = data.destination
    with requests.Session() as session:
        session.trust_env = False
        if data.action in {'preview', 'enqueue'}:
            body = {'text': url, 'destination': dest}
            items = _call(session, 'preview', body).get('items')
            if not isinstance(items, list) or len(items) != 1 or not isinstance(items[0], dict):
                raise DownloadError('請選擇一筆有效的書籤網址。')
            item = items[0]
            if not item.get('supported'):
                raise DownloadError('不支援此書籤。' + str(item.get('reason', '')))
            target = _target(session, dest)
            proof = _proof('preview', item_id, url, dest, target, item.get('source_key'))
            if data.action == 'preview':
                spec = ROUTES.get(item.get('route'))
                target_work = work_target(url)
                return {'proof': proof, 'target': target, 'site': item.get('site'), 'url': url,
                        'work_key': item.get('work_key') or (target_work[0] if target_work else None),
                        'capabilities': item.get('capabilities') or (spec.capabilities() if spec else {})}
            _check(data.proof, proof)
            body['expected_eagle_library' if dest == 'eagle' else 'local_root'] = target
            jobs = _call(session, 'jobs', body, write=True).get('jobs')
            if not isinstance(jobs, list) or len(jobs) != 1 or not isinstance(jobs[0], dict):
                raise DownloadError('無法確認排程，請查看下載器。')
            job = jobs[0]
        else:
            if not data.job_id:
                raise DownloadError('缺少任務編號。')
            _check(data.proof, _proof('job', item_id, url, dest, data.job_id))
            path = 'jobs/' + data.job_id
            job = _call(session, path)
            if job.get('destination') != dest or job.get('id') != data.job_id:
                raise DownloadError('下載任務不符。')
            if data.action == 'retry' and _target(session, dest) != job.get('destination_path'):
                raise DownloadError('請先切回原本的下載目的地。')
            if data.action != 'status':
                job = _call(session, path + '/' + data.action, {}, write=True)
        job_id = job.get('id')
        if not isinstance(job_id, str) or not re.fullmatch('[0-9a-f]{32}', job_id) or not job.get('status'):
            raise DownloadError('無法確認任務，請查看下載器。')
        return dict(job_id=job_id, proof=_proof('job', item_id, url, dest, job_id),
                    status=job['status'], message=job.get('error') or job.get('message'),
                    completed=job.get('completed'), total=job.get('total'), target=job.get('destination_path'))
