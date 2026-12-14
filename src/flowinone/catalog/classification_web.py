"""Classification settings and item editing on the existing management surface."""
from flask import abort, flash, redirect, render_template, request, url_for
from pydantic import Field, StrictStr

from src.flowinone.web.api import ApiInput, ApiOutput, api_error, parse_json, validated_json
from .classification import ClassificationService
from .http import bp, _database
from .inventory import InventoryService


class ClassificationUpdate(ApiInput):
    values: dict[str, list[StrictStr]] = Field(default_factory=dict, max_length=100)
    reset: list[StrictStr] = Field(default_factory=list, max_length=100)
    tags: list[StrictStr] | None = Field(default=None, max_length=100)


def _settings(error=None):
    return render_template('manage.html', management='classification', title='分類欄位 · Flowinone',
                           classification=ClassificationService(_database()).settings(), classification_error=error)


@bp.get('/library/classification/')
def classification_settings():
    return _settings()


@bp.post('/library/classification/')
def classification_settings_update():
    service = ClassificationService(_database())
    action = request.form.get('action')
    try:
        if action == 'field':
            service.save_field(request.form.get('key', ''), request.form.get('label', ''),
                               request.form.get('kind', ''), request.form.get('options', '').splitlines())
        elif action == 'mapping':
            service.save_mapping(request.form.get('domain', ''), request.form.get('source_label', ''), request.form.get('field_key', ''))
        elif action == 'delete_mapping':
            service.delete_mapping(request.form.get('domain', ''), request.form.get('source_label', ''))
        elif action == 'reparse':
            count = service.reparse()
            flash(f'已從保存原文重新解析 {count} 筆來源紀錄。', 'classification')
        else:
            raise ValueError('未知的操作。')
    except ValueError as exc:
        return _settings(str(exc)), 400
    if action != 'reparse':
        flash('分類設定已儲存。網站對應變更已套用至保存的原文。', 'classification')
    return redirect(url_for('catalog.classification_settings'))


@bp.post('/library/items/<item_id>/classification/')
def classification_edit(item_id):
    service = ClassificationService(_database())
    values, reset = {}, []
    for field in service.settings()['fields']:
        key = field['key']
        mode = request.form.get('mode_' + key, 'keep')
        if mode == 'source':
            reset.append(key)
        elif mode == 'user':
            values[key] = request.form.get('value_' + key, '').splitlines()
        elif mode != 'keep':
            abort(400, description='未知的欄位模式。')
    try:
        service.update(item_id, values, reset=reset, tags=request.form.get('personal_tags', '').splitlines())
    except LookupError:
        abort(404)
    except ValueError as exc:
        # Keep the submitted form available for correction, including empty overrides.
        from src.flowinone.web.ui import ITEM_TYPE_LABELS
        from .inventory import SOURCE_LABELS, STATUS_LABELS
        return render_template('manage.html', management='inventory-detail', item=InventoryService(_database()).get(item_id),
            fields=service.settings()['fields'], classification_error=str(exc), submitted=request.form,
            item_type_labels=ITEM_TYPE_LABELS, source_labels=SOURCE_LABELS, status_labels=STATUS_LABELS), 400
    flash('分類與個人標籤已儲存。', 'classification')
    return redirect(url_for('local.inventory_detail', item_id=item_id))


@bp.get('/api/catalog/classification')
def api_classification_settings():
    return validated_json(ClassificationService(_database()).settings(), ApiOutput)


@bp.patch('/api/catalog/items/<item_id>/classification')
def api_classification_edit(item_id):
    payload = parse_json(ClassificationUpdate)
    try:
        ClassificationService(_database()).update(item_id, payload.values, reset=payload.reset, tags=payload.tags)
        item = InventoryService(_database()).get(item_id)
        return validated_json({'id': item_id, 'classification': item['classification'], 'tags': item['tags']}, ApiOutput)
    except LookupError:
        return api_error('找不到收藏。', 404)
    except ValueError as exc:
        return api_error(str(exc), 400)
