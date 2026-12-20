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


def _alias_scope():
    from .query import CatalogQuery
    from src.flowinone.web.browse_sources import current_sources
    return CatalogQuery.create(sources=current_sources())


def _settings(error=None,alias_preview=None):
    from .aliases import AliasService
    aliases=AliasService(_database())
    query=_alias_scope()
    return render_template('manage.html', management='classification', title='分類欄位 · Flowinone',
                           alias_rows=aliases.mapping().rows,alias_choices=aliases.choices(query),alias_preview=alias_preview,
                           classification=ClassificationService(_database()).settings(), classification_error=error)


@bp.get('/library/classification/')
def classification_settings():
    return _settings()


@bp.post('/library/classification/')
def classification_settings_update():
    service = ClassificationService(_database())
    action = request.form.get('action')
    try:
        if action in {'alias_preview','alias_save','alias_delete'}:
            from .aliases import AliasService
            aliases=AliasService(_database())
            kind,alias,canonical=(request.form.get(key,'') for key in ('alias_kind','alias_name','canonical_name'))
            if action=='alias_preview':
                return _settings(alias_preview=aliases.preview(kind,alias,canonical,_alias_scope()))
            if action=='alias_save':
                aliases.save(kind,alias,canonical)
                flash('別名已套用至查詢與主題；來源原文與人工欄位仍保留。','classification')
            else:
                aliases.delete(kind,alias)
                flash('已移除名稱對應，原始名稱恢復各自查詢。','classification')
            return redirect(request.full_path.rstrip('?') + '#classification-aliases')
        elif action == 'field':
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
    return redirect(request.full_path.rstrip('?'))


def save_classification_form(service, item_id, field_keys, *, default_tags=None):
    values, reset = {}, []
    for key in field_keys:
        mode = request.form.get('mode_' + key, 'keep')
        if mode == 'source':
            reset.append(key)
        elif mode == 'user':
            values[key] = request.form.get('value_' + key, '').splitlines()
        elif mode != 'keep':
            abort(400, description='未知的欄位模式。')
    tags = request.form.get('personal_tags', default_tags)
    service.update(item_id, values, reset=reset, tags=tags.splitlines() if tags is not None else None)


@bp.post('/library/items/<item_id>/classification/')
def classification_edit(item_id):
    service = ClassificationService(_database())
    try:
        save_classification_form(service, item_id,
                                 (field['key'] for field in service.settings()['fields']), default_tags='')
    except LookupError:
        abort(404)
    except ValueError as exc:
        if request.headers.get('X-Flowinone-Fragment') == 'tags':
            return {'error': str(exc)}, 400
        # Keep the submitted form available for correction, including empty overrides.
        from src.flowinone.web.ui import ITEM_TYPE_LABELS
        from .inventory import SOURCE_LABELS, STATUS_LABELS
        return render_template('manage.html', management='inventory-detail', item=InventoryService(_database()).get(item_id),
            fields=service.settings()['fields'], classification_error=str(exc), submitted=request.form,
            item_type_labels=ITEM_TYPE_LABELS, source_labels=SOURCE_LABELS, status_labels=STATUS_LABELS), 400
    if request.headers.get('X-Flowinone-Fragment') == 'tags':
        return {'message': '分類與個人標籤已儲存。'}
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
