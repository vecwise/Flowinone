"""Confirmed single-asset writes in the pinned Eagle library."""
import json

from flask import current_app, request
from itsdangerous import BadSignature, URLSafeTimedSerializer
from sqlalchemy import text

from src.eagle_api.client import EagleAdminClient
from src.file_handler.eagle_integration import _extract_folder_ids
from src.file_handler.paths import IMAGE_EXTENSIONS, VIDEO_EXTENSIONS
from src.file_handler.models import ExternalServiceError
from src.flowinone.catalog import eagle_library
from src.flowinone.catalog.sync import CatalogSyncService


def _tickets():
    return URLSafeTimedSerializer(current_app.secret_key, salt='eagle-folder-trash')


def supported_asset(item):
    return str(item.get('ext') or '').lower().lstrip('.') in IMAGE_EXTENSIONS | VIDEO_EXTENSIONS


def management_ticket(signature, folder, card):
    return _tickets().dumps([signature, folder, card['id'], card['title']])


def _synchronize(db, item_id, remaining):
    try:
        result = CatalogSyncService(db).sync(['eagle'])
        if result['eagle']['status'] == 'complete':
            with db.engine.connect() as conn:
                active = conn.execute(text("""SELECT metadata_json FROM catalog_origins
                    WHERE source_kind='eagle' AND source_key=:key AND stale=0"""), {'key': item_id}).first()
                if remaining is None and not active:
                    return {'synced': True}
                if remaining is not None and active and sorted(_extract_folder_ids(
                        json.loads(active[0]).get('folders'))) == sorted(remaining):
                    return {'synced': True}
    except Exception:
        current_app.logger.exception('Could not reconcile Eagle after an asset update')
    effect = '已移至 Eagle 垃圾桶' if remaining is None else '已從 Eagle 資料夾移出'
    return {'synced': False, 'error': effect + '，但 Flowinone 尚未同步完成。請重新同步 Eagle。'}, 502


def move_to_trash(db, folder):
    phase = request.form.get('phase')
    action = request.form.get('action', 'trash')
    if action not in {'trash', 'detach'} or (action == 'detach' and not folder):
        return {'error': '請在 Eagle 資料夾中選擇要移出的素材。'}, 400
    try:
        data = _tickets().loads(request.form.get('ticket', ''), max_age=300 if phase == 'confirm' else 3600)
    except BadSignature:
        return {'error': '操作已過期，請重新整理。'}, 409
    if (phase, len(data)) not in {('preview', 4), ('confirm', 5)} or data[1] != folder:
        return {'error': '請先確認要移除的素材。'}, 400
    signature, _, item_id, title = data[:4]
    library = eagle_library.EagleLibraryService(db)
    if signature != (library.primary() or {}).get('signature'):
        return {'error': '主要庫已變更，請重新整理。'}, 409
    with EagleAdminClient() as client:
        result = client.get_items(id=item_id)
        envelope = result.get('data')
        rows = envelope.get('data') if isinstance(envelope, dict) else None
        if result.get('status') != 'success' or not isinstance(rows, list) or len(rows) != 1:
            return {'error': '無法確認 Eagle 素材，請重新整理。'}, 409
        item = rows[0]
        if not isinstance(item, dict) or not supported_asset(item):
            return {'error': '此操作只支援圖片與影片。'}, 409
        raw = item.get('folders')
        if not isinstance(raw, list) or len(_extract_folder_ids(raw)) != len(raw):
            return {'error': '無法核對 Eagle 資料夾，請重新整理。'}, 409
        folders = _extract_folder_ids(raw)
        if (item.get('id') != item_id or item.get('name') != title or item.get('isDeleted')
                or (folder and folder not in folders)):
            return {'error': '素材已變更或不在這個資料夾，請重新整理。'}, 409
        snapshot = [action, sorted(folders), item['ext']]
        if phase == 'preview':
            return {'title': title, 'count': len(folders), 'ticket': _tickets().dumps([*data, snapshot])}
        if data[4] != snapshot:
            return {'error': '素材所屬資料夾已變更，請重新確認。'}, 409
        # Recheck live identity immediately before the only external write.
        try:
            live = eagle_library.get_eagle_catalog_source(force=True)
            if library.require_source(live, require_pin=True) != signature:
                raise eagle_library.EagleLibraryError('主要庫已變更')
        except (eagle_library.EagleLibraryError, ExternalServiceError):
            return {'error': '無法確認目前的 Eagle 主要庫，已停止操作。'}, 409
        remaining = [key for key in folders if key != folder] if action == 'detach' else None
        changes = {'folders': remaining} if remaining is not None else {'isDeleted': True}
        result = client.update_item(item_id, **changes)
        updated = result.get('data')
        if (result.get('status') != 'success' or not isinstance(updated, dict)
                or updated.get('id') != item_id):
            return {'error': '無法確認移除結果，請先檢查 Eagle。'}, 502
        if remaining is None:
            if updated.get('isDeleted') is not True:
                return {'error': '無法確認移除結果，請先檢查 Eagle 垃圾桶。'}, 502
        elif (updated.get('isDeleted') or not isinstance(updated.get('folders'), list)
              or sorted(_extract_folder_ids(updated['folders'])) != sorted(remaining)):
            return {'error': '無法確認移出結果，請先檢查 Eagle 資料夾。'}, 502
    return _synchronize(db, item_id, remaining)
