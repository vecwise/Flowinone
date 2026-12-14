"""Persistent browser mode shared by browsing/search/recommendation entries."""
from dataclasses import replace
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from flask import Blueprint, abort, jsonify, redirect, request, url_for

from src.flowinone.catalog.modes import MODES, MODE_LABELS, normalize_mode

COOKIE_NAME = 'flowinone_browse_mode'
bp = Blueprint('browse_modes', __name__)


def mode_preference():
    value = request.cookies.get(COOKIE_NAME, '')
    return value if value in MODE_LABELS else ''


def current_mode():
    path_mode = (request.view_args or {}).get('mode') if request.endpoint in {'catalog.collection_home','catalog.collection_directory'} else ''
    if path_mode in MODE_LABELS:
        return path_mode
    return mode_preference() or (request.args.get('mode') if request.args.get('mode') in MODE_LABELS else 'non-h')


def apply_mode_preference(query):
    mode = mode_preference() or query.mode or 'non-h'
    return replace(query, mode=mode, cursor='' if query.mode and query.mode != mode else query.cursor)


def remember_mode(response, mode):
    response.set_cookie(COOKIE_NAME, mode, max_age=365 * 24 * 60 * 60,
                        httponly=True, samesite='Lax', secure=request.is_secure)
    response.headers['Cache-Control'] = 'no-store'
    return response


@bp.post('/browse-mode/')
def select_mode():
    try:
        mode = normalize_mode(request.form.get('mode'))
    except ValueError as exc:
        abort(400, description=str(exc))
    from .ui_variants import is_ui_url
    value = request.form.get('return_to', '')
    if not is_ui_url(value):
        value = url_for('catalog.collection_home', mode=mode)
    from .browse_channels import channel_for_url
    channel = channel_for_url(value)
    if channel and urlsplit(value).path != '/navigator/':
        from .ui import safe_browse_return
        from urllib.parse import parse_qs
        original = parse_qs(urlsplit(value).query).get('return_to', [''])[0]
        value = safe_browse_return(original) or url_for('catalog.navigator_page', channel=channel)
    target = urlsplit(value)
    if target.path.rstrip('/') == '/navigator':
        pairs = [(key, value) for key, value in parse_qsl(target.query)
                 if key not in {'mode', 'cursor', 'resume_scroll', 'context', 'return_to', 'view'}]
        from src.flowinone.catalog.collections import get_collection
        target_key = dict(pairs).get('target', '')
        if target_key.startswith('collection:'):
            try:
                collection_mode = get_collection(target_key.partition(':')[2]).mode
                incompatible = bool(collection_mode and collection_mode != mode)
            except LookupError:
                incompatible = True
            if incompatible:
                pairs = [(key, value) for key, value in pairs if key not in {'target', 'media', 'folder'}]
        pairs.extend([('mode', mode), ('resume_scroll', '0')])
        destination = urlunsplit(('', '', target.path, urlencode(pairs), ''))
    else:
        destination = url_for('catalog.collection_home', mode=mode)
    return remember_mode(redirect(destination, code=303), mode)


@bp.get('/api/browse-mode')
def mode_state():
    response = jsonify({'mode': current_mode()})
    response.headers['Cache-Control'] = 'no-store'
    return response


def register_browse_modes(app):
    app.register_blueprint(bp)

    @app.before_request
    def validate_single_mode():
        if len(request.args.getlist('mode')) > 1 or len(request.form.getlist('mode')) > 1:
            abort(400, description='一次只能選擇一個瀏覽模式。')

    @app.context_processor
    def mode_context():
        return {'browse_mode': current_mode(), 'browse_modes': MODES,
                'browse_mode_label': MODE_LABELS[current_mode()]}

    @app.after_request
    def avoid_mode_stale_pages(response):
        if response.mimetype == 'text/html' or request.path.startswith('/api/catalog/'):
            response.headers['Cache-Control'] = 'no-store'
            response.vary.add('Cookie')
        return response
