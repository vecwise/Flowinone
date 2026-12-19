"""Remove direct memberships through Eagle v2. Native folders remain intact."""
import hashlib
import json
import os
from uuid import uuid4

from flask import current_app, request
from itsdangerous import BadSignature, URLSafeTimedSerializer

from src.eagle_api.client import EagleAdminClient, EagleAPIError
from src.file_handler.models import ExternalServiceError
from src.flowinone.catalog import eagle_library
from .eagle_trash import _synchronize, supported_asset


def _tickets():
    return URLSafeTimedSerializer(current_app.secret_key, salt='eagle-direct-members')


def folder_ticket(signature, key, title):
    return _tickets().dumps([signature, key, title])


def _check_library(service, signature):
    live = eagle_library.get_eagle_catalog_source(force=True)
    if service.require_source(live, require_pin=True) != signature:
        raise ValueError('主要庫已變更')


def _snapshot(client, signature, key, title):
    library, folders = eagle_library.get_eagle_catalog_folders(detailed=True)
    if library != signature or folders.get(key, {}).get('name') != title:
        raise ValueError('資料夾已變更')
    rows = {}
    seen = 0
    total = None
    for page in client.iter_pages('item/get', method='POST', payload={'folders': [key]}):
        if page.offset != seen or total not in (None, page.total):
            raise ValueError('素材清單已變更')
        total = page.total
        seen += len(page.items)
        for row in page.items:
            if not isinstance(row, dict) or not isinstance(row.get('folders'), list):
                raise ValueError('無法確認素材關聯')
            if row.get('isDeleted') or key not in row['folders']:
                continue  # Some versions include descendants.
            member = _member(row)
            if member['id'] in rows:
                raise ValueError('重複素材')
            rows[member['id']] = member
    if seen != total:
        raise ValueError('素材清單不完整')
    return rows


def _member(row):
    folders = row.get('folders')
    if (not row.get('id') or not isinstance(folders, list) or not all(isinstance(f, str) and f for f in folders)
            or len(set(folders)) != len(folders) or not supported_asset(row)):
        raise ValueError('有無法確認的素材')
    return dict(id=row['id'], name=row.get('name'), ext=row['ext'], folders=sorted(folders),
                url=row.get('url') or row.get('website') or row.get('original_url') or '', deleted=bool(row.get('isDeleted')))


def _read(client, key):
    result = client.get_items(id=key)
    envelope = result.get('data')
    rows = envelope.get('data') if isinstance(envelope, dict) else None
    if (result.get('status') != 'success' or not isinstance(rows, list) or len(rows) != 1
            or not isinstance(rows[0], dict) or rows[0].get('id') != key):
        raise ValueError('素材已變更')
    return _member(rows[0])


def _apply(db, service, client, signature, key, title, rows, policy):
    changes = {}
    audit = db.path.parent / 'eagle-audit'
    try:
        audit.mkdir(mode=0o700, exist_ok=True)
        with (audit / f'{uuid4().hex}.jsonl').open('x', encoding='utf-8') as log:
            for item_id, row in rows.items():
                remaining = [f for f in row['folders'] if f != key]
                trash = policy == 'all' or (policy == 'exclusive' and not remaining)
                payload = {'isDeleted': True} if trash else {'folders': remaining}
                if _read(client, item_id) != row:
                    raise ValueError('素材已變更')
                _check_library(service, signature)
                log.write(json.dumps(dict(library=signature, folder=key, id=item_id,
                    oldUrl=row['url'], newUrl=row['url'], oldFolders=row['folders'],
                    oldDeleted=False, changes=payload)) + '\n')
                log.flush()
                os.fsync(log.fileno())
                result = client.update_item(item_id, **payload)
                updated = result.get('data')
                if result.get('status') != 'success' or not isinstance(updated, dict) or updated.get('id') != item_id:
                    raise ValueError('無法確認寫入')
                if trash:
                    if updated.get('isDeleted') is not True:
                        raise ValueError('無法確認垃圾桶狀態')
                elif updated.get('isDeleted') or updated.get('folders') != remaining:
                    if _read(client, item_id) != dict(row, folders=remaining):
                        raise ValueError('無法確認資料夾關聯')
                changes[item_id] = None if trash else remaining
            _check_library(service, signature)
            if _snapshot(client, signature, key, title):
                raise ValueError('資料夾仍有素材')
    except (EagleAPIError, ExternalServiceError, eagle_library.EagleLibraryError, ValueError, OSError):
        current_app.logger.exception('Eagle folder operation interrupted')
        _synchronize(db, signature, changes)
        return {'error': f'操作中斷，已確認 {len(changes)} 筆寫入。請核對 Eagle 並重新同步。'}, 502
    return _synchronize(db, signature, changes)


def manage_folder(db):
    phase = request.form.get('phase')
    policy = request.form.get('policy')
    if phase not in ('preview', 'confirm') or policy not in ('keep', 'exclusive', 'all'):
        return {'error': '請選擇處理方式。'}, 400
    try:
        data = _tickets().loads(request.form.get('ticket', ''), max_age=300 if phase == 'confirm' else 3600)
        if len(data) != (5 if phase == 'confirm' else 3):
            raise ValueError('請重新確認')
        signature, key, title = data[:3]
        service = eagle_library.EagleLibraryService(db)
        _check_library(service, signature)
        with EagleAdminClient() as client:
            rows = _snapshot(client, signature, key, title)
            digest = hashlib.sha256(json.dumps(rows, sort_keys=True).encode()).hexdigest()
            if phase == 'preview':
                return {'title': title, 'count': len(rows),
                        'shared': sum(len(row['folders']) > 1 for row in rows.values()),
                        'ticket': _tickets().dumps([*data, policy, digest])}
            if not rows or data[3:] != [policy, digest]:
                raise ValueError('確認內容已變更')
            return _apply(db, service, client, signature, key, title, rows, policy)
    except (BadSignature, ValueError, EagleAPIError, ExternalServiceError, eagle_library.EagleLibraryError):
        return {'error': '無法核對主要庫、資料夾或素材，請重新整理並確認僅含支援的圖片與影片。'}, 409
