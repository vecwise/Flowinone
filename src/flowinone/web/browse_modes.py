"""Persistent browser mode shared by browsing/search/recommendation entries."""
from dataclasses import replace
from urllib.parse import parse_qs, parse_qsl, urlencode, urlsplit, urlunsplit

from flask import Blueprint, abort, jsonify, redirect, request, url_for

from src.flowinone.catalog.channels import MEDIA_CHANNELS, MODE_CHANNELS
from src.flowinone.catalog.modes import MODES, MODE_LABELS, normalize_mode
from .browse_channels import channel_for_url, current_channel, media_scope_return, navigator_return

COOKIE_NAME = 'flowinone_browse_mode'
MEDIA_SCOPE_COOKIE = 'flowinone_media_scope'
MEDIA_SCOPES = ('non-h', 'h')
bp = Blueprint('browse_modes', __name__)


def mode_preference():
    value = request.cookies.get(COOKIE_NAME, '')
    return value if value in MODE_LABELS else ''


def browse_mode_for(channel, mode='', *, allow_music=False):
    if channel in MODE_CHANNELS:
        return channel
    if channel in MEDIA_CHANNELS:
        if mode in MEDIA_SCOPES or (allow_music and mode == 'music'):
            return mode
        preferred = request.cookies.get(MEDIA_SCOPE_COOKIE, '')
        if preferred in MEDIA_SCOPES:
            return preferred
        legacy = mode_preference()
        return legacy if legacy in MEDIA_SCOPES else 'non-h'
    return mode_preference() or mode or 'non-h'


def current_mode():
    path_mode = (request.view_args or {}).get('mode') if request.endpoint in {'catalog.collection_home','catalog.collection_directory'} else ''
    if path_mode in MODE_LABELS:
        return path_mode
    channel = current_channel()
    mode = request.args.get('mode', '')
    if mode == 'h' and request.args.get('target', '').startswith('collection:topic-'):
        return 'h'
    if request.args.get('return_to'):
        original = navigator_return(request.args.to_dict(flat=False))
        params = parse_qs(urlsplit(original or '').query)
        if params.get('mode') == ['h'] and params.get('target', [''])[0].startswith('collection:topic-'):
            return 'h'
    if channel and request.args.get('return_to'):
        mode = mode or params.get('mode', [''])[0]
        original_channel = channel_for_url(original)
        if not mode and original_channel in MODE_CHANNELS:
            mode = original_channel
    album_reader = channel == 'album' and request.args.get('album_reading') in ('1', 'true', 'yes')
    return browse_mode_for(channel, mode if mode in MODE_LABELS else '', allow_music=album_reader
                           or request.endpoint in {'catalog.album_page', 'catalog.video_watch'})


def apply_mode_preference(query):
    if query.mode == 'h' and query.target.startswith('collection:topic-'):
        return query
    allow_music = query.album_reading or request.endpoint == 'catalog.album_page'
    if query.channel in MEDIA_CHANNELS and query.mode == 'music' and not allow_music:
        # Existing media links that explicitly select music open the same set in Music.
        return replace(query, channel='music', cursor='')
    mode = browse_mode_for(query.channel, query.mode, allow_music=allow_music)
    return replace(query, mode=mode, cursor='' if query.mode and query.mode != mode else query.cursor)


def remember_mode(response, mode, *, cookie=COOKIE_NAME):
    response.set_cookie(cookie, mode, max_age=365 * 24 * 60 * 60,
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
    media_scope = request.form.get('scope') == 'media'
    valid_return = is_ui_url(value)
    channel = channel_for_url(value) if valid_return else ''
    if media_scope:
        if channel not in MEDIA_CHANNELS or mode not in MEDIA_SCOPES:
            abort(400, description='影片與圖集的範圍可選 H 或 non-H。')
        value = media_scope_return(value, channel)
    if not valid_return:
        value = url_for('catalog.collection_home', mode=mode)
    if channel and urlsplit(value).path.rstrip('/') != '/navigator':
        value = navigator_return(parse_qs(urlsplit(value).query)) or url_for('catalog.navigator_page', channel=channel)
    target = urlsplit(value)
    if target.path.rstrip('/') == '/navigator':
        reset = {'mode', 'cursor', 'resume_scroll', 'context', 'return_to'}
        if not media_scope:
            reset.add('view')
        pairs = [(key, value) for key, value in parse_qsl(target.query) if key not in reset]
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
    return remember_mode(redirect(destination, code=303), mode,
                         cookie=MEDIA_SCOPE_COOKIE if media_scope else COOKIE_NAME)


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
        mode = current_mode()
        channel = current_channel()
        return {'browse_mode': mode, 'browse_modes': MODES, 'browse_mode_label': MODE_LABELS[mode],
                'scoped_browse_mode': bool(channel),
                'media_scope_options': tuple((key, MODE_LABELS[key]) for key in MEDIA_SCOPES)
                if channel in MEDIA_CHANNELS and mode in MEDIA_SCOPES else ()}

    @app.after_request
    def avoid_mode_stale_pages(response):
        if response.mimetype == 'text/html' or request.path.startswith('/api/catalog/'):
            response.headers['Cache-Control'] = 'no-store'
            response.vary.add('Cookie')
        if request.endpoint in ('catalog.navigator_page', 'catalog.album_page', 'catalog.collection_home',
                                'catalog.collection_directory'):
            response.vary.add('X-Flowinone-Fragment')
        return response
