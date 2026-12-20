"""Create, inspect and maintain custom smart Collections in management."""
from flask import abort, flash, redirect, render_template, request, url_for
from sqlalchemy import text

from .http import bp, _database
from .collections import Collection
from .modes import MODE_LABELS, normalize_mode
from .query import CatalogQuery, CATALOG_SOURCES, COPY_STATUS_LABELS
from .smart_collections import SmartCollectionService, empty_rules
from .topic_collections import TopicCollectionService
from src.flowinone.web.browse_modes import current_mode
from src.flowinone.web.browse_sources import current_sources, SOURCE_OPTIONS


def _service():
    return SmartCollectionService(_database())


@bp.get('/library/collections/')
def collection_settings():
    return render_template('manage.html', management='collections', title='智慧 Collections · Flowinone',
                           custom_collections=_service().list(), mode_labels=MODE_LABELS,
                           topic_collections=TopicCollectionService(_database()).list())


def _form_values(entry=None):
    rules = entry.rules if entry else empty_rules()
    mode = entry.mode if entry else current_mode()
    if not entry and request.args.get('mode'):
        mode = normalize_mode(request.args['mode'])
    if not entry and request.args.get('capture') == '1':
        from .blueprint import _navigator_query
        query = _navigator_query()
        rules, mode = _service().from_query(query), query.mode
    return {'label': entry.label if entry else '', 'description': entry.description if entry else '',
            'mode': mode, 'rules': rules}


def _posted_values():
    from .smart_collections import FILTER_KEYS
    filters = {key: request.form.get(key, '') for key in FILTER_KEYS
               if key not in {'sources', 'attribute', 'favorite', 'unviewed'}}
    filters['sources'] = request.form.getlist('sources')
    filters['favorite'], filters['unviewed'] = 'favorite' in request.form, 'unviewed' in request.form
    filters['attribute'] = [] if request.form.get('clear_attributes') else request.form.getlist('attribute')
    if request.form.get('clear_captured_range'):
        filters['target'], filters['folder'] = '', ''
    if request.form.get('clear_site_domain'):
        filters['site_domain'] = ''
    relative = request.form.get('relative_days', '').strip()
    return {'label': request.form.get('label', ''), 'description': request.form.get('description', ''),
            'mode': request.form.get('collection_mode', ''), 'rules': {
                'keywords': request.form.get('keywords', '').splitlines(),
                'tags': request.form.get('tags', '').replace(',', '\n').replace('，', '\n').splitlines(),
                'folders': request.form.getlist('folders'), 'match': request.form.get('match', 'any'),
                'tag_mode': request.form.get('tag_mode', 'any'), 'filters': filters,
                **({'relative_days':int(relative)} if relative else {})}}


@bp.route('/library/collections/new/', methods=['GET', 'POST'])
@bp.route('/library/collections/<key>/edit/', methods=['GET', 'POST'])
def collection_editor(key=None):
    from .browse import CatalogService
    from .blueprint import ITEM_TYPE_LABELS
    from .media import MEDIA_LABELS
    service = _service()
    try:
        entry = service.get(key) if key else None
    except LookupError:
        abort(404, description='找不到這個自訂 Collection。')
    inline = not key and request.headers.get('X-Flowinone-Fragment') == 'collection'
    values, error, count = None, None, None
    try:
        values = _posted_values() if request.method == 'POST' else _form_values(entry)
        if request.method == 'POST':
            mode = normalize_mode(values['mode'])
            rules = service.validate_rules(values['rules'])
            if request.form.get('action') == 'save':
                saved = service.save(values['label'], mode, values['description'], rules, key=key)
                if inline:
                    return {'message': f'「{saved.label}」已儲存到 {MODE_LABELS[saved.mode]} 首頁。'}
                flash(f'「{saved.label}」已儲存到 {MODE_LABELS[saved.mode]} 首頁。', 'collection')
                return redirect(url_for('catalog.collection_editor', key=saved.key))
            if request.form.get('action') != 'preview':
                raise ValueError('請選擇預覽或儲存集合。')
            temporary = Collection('preview', values['label'] or '預覽', mode, values['description'], (), rules=rules)
            sql, params = service.predicate(temporary, sources=current_sources(),
                                           eagle_allowed=CatalogService(_database())._eagle_allowed(),
                                           archive=rules['filters'].get('archive', 'active'))
            with _database().engine.connect() as conn:
                count = conn.execute(text(f'SELECT COUNT(*) FROM catalog_items i WHERE {sql}'), params).scalar()
    except ValueError as exc:
        error = str(exc)
        values = values or {'label': '', 'description': '', 'mode': current_mode(), 'rules': empty_rules()}
    if inline and request.method == 'POST':
        return ({'error': error}, 400) if error else {'count': count}
    options = dict(service.folder_options())
    for folder in values['rules']['folders']:
        options.setdefault(folder, '原資料夾（目前未在索引選單中，保留原參照） · ' + folder)
    captured_range = None
    if values['rules']['filters'].get('target'):
        from .targets import BrowseTargetService
        try:
            captured_range = BrowseTargetService(_database()).describe(values['rules']['filters']['target'])['label']
        except (LookupError, ValueError):
            captured_range = '原範圍目前無法使用（保留原參照）'
    filters = values['rules']['filters']
    try:
        extra_active = CatalogQuery.create(**filters).has_filters()
    except ValueError as exc:
        # Rendering a rejected captured filter must keep its correction controls usable.
        error, extra_active = error or str(exc), True
    template = 'components/_smart_collection_editor.html' if inline else 'manage.html'
    return render_template(template, inline=inline, management='collection-editor', title='智慧 Collection · Flowinone',
                           copy_status_labels=COPY_STATUS_LABELS,
                           collection_form=values, editing=entry, collection_error=error, collection_preview=count,
                           folder_options=list(options.items()), mode_labels=MODE_LABELS, source_options=SOURCE_OPTIONS,
                           media_options=MEDIA_LABELS, item_types=ITEM_TYPE_LABELS, all_sources=CATALOG_SOURCES,
                           captured_range=captured_range, extra_active=extra_active), 400 if error else 200


@bp.post('/library/collections/<key>/delete/')
def collection_delete(key):
    try:
        entry = _service().get(key)
        _service().delete(key)
    except LookupError:
        abort(404)
    flash(f'已移除「{entry.label}」集合；原始資源仍保留。', 'collection')
    return redirect(url_for('catalog.collection_settings'))
