"""Resolve browse modes from the current URL or query."""
from dataclasses import replace
from urllib.parse import parse_qs, parse_qsl, quote, urlencode, urlsplit, urlunsplit

from flask import Blueprint, abort, jsonify, redirect, request, url_for
from werkzeug.datastructures import MultiDict

from src.flowinone.catalog.channels import MEDIA_CHANNELS, MODE_CHANNELS
from src.flowinone.catalog.mode_compat import LEGACY_ATTRIBUTES, LEGACY_MODES, collection_key
from src.flowinone.catalog.modes import MODES, MODE_LABELS, normalize_mode
from .browse_channels import channel_for_url, current_channel, media_scope_return, navigator_return

DEFAULT_MODE = 'general'
MEDIA_SCOPES = ('general', 'nsfw')
bp = Blueprint('browse_modes', __name__)


def browse_mode_for(channel, mode='', *, allow_music=False):
    if channel in MODE_CHANNELS:
        return channel
    if channel in MEDIA_CHANNELS:
        if mode in MEDIA_SCOPES or (allow_music and mode == 'music'):
            return mode
        return DEFAULT_MODE
    return mode if mode in MODE_LABELS else DEFAULT_MODE


def _url_mode(path, params):
    if path.startswith('/home/'):
        segment = path.split('/')[2]
        if segment in MODE_LABELS:
            return segment
    # Chrome's old mode parameter selects a bookmark focus profile.
    key = 'browse_mode' if path.startswith('/chrome/') else 'mode'
    mode = params.get(key, [''])[0].strip().lower()
    return mode if mode in MODE_LABELS else ''


def mode_for_url(value):
    target = urlsplit(value)
    params = parse_qs(target.query)
    channel = channel_for_url(value)
    mode = _url_mode(target.path, params)
    if not mode:
        original = urlsplit(navigator_return(params) or '')
        mode = _url_mode(original.path, parse_qs(original.query)) or channel_for_url(original.geturl())
    if mode == 'nsfw' and params.get('target', [''])[0].startswith('collection:topic-'):
        return 'nsfw'
    album_reader = target.path.startswith('/albums/') or (
        channel == 'album' and params.get('album_reading', [''])[0] in ('1', 'true', 'yes'))
    return browse_mode_for(channel, mode, allow_music=album_reader)


def browse_request_url():
    # Flask decodes path components, including literal ? and # in file names.
    return urlunsplit(('', '', quote(request.path), request.query_string.decode('latin-1'), ''))


def current_mode():
    return mode_for_url(browse_request_url())


def with_browse_mode(value, mode):
    if not value or not mode:
        return value
    target = urlsplit(value)
    if target.scheme or target.netloc or not target.path.startswith('/'):
        return value
    pairs = parse_qsl(target.query, keep_blank_values=True)
    key = 'browse_mode' if target.path.startswith('/chrome/') else 'mode'
    if any(name == key for name, _ in pairs):
        return value
    return urlunsplit(target._replace(query=urlencode([*pairs, (key, mode)])))


def apply_mode_preference(query):
    if query.mode == 'nsfw' and query.target.startswith('collection:topic-'):
        return query
    allow_music = query.album_reading or request.endpoint == 'catalog.album_page'
    if query.channel in MEDIA_CHANNELS and query.mode == 'music' and not allow_music:
        # Existing media links that explicitly select music open the same set in Music.
        return replace(query, channel='music', cursor='')
    mode = browse_mode_for(query.channel, query.mode, allow_music=allow_music)
    return replace(query, mode=mode, cursor='' if query.mode and query.mode != mode else query.cursor)


@bp.post('/browse-mode/')
def select_mode():
    try:
        mode = normalize_mode(request.form.get('mode'))
    except ValueError as exc:
        abort(400, description=str(exc))
    from .ui_variants import is_ui_url
    from .browse_sources import explicit_sources
    value = request.form.get('return_to', '')
    media_scope = request.form.get('scope') == 'media'
    valid_return = is_ui_url(value)
    sources = explicit_sources(MultiDict(parse_qsl(urlsplit(value).query))) if valid_return else ()
    channel = channel_for_url(value) if valid_return else ''
    if media_scope:
        if channel not in MEDIA_CHANNELS or mode not in MEDIA_SCOPES:
            abort(400, description='影片與圖集的範圍可選 NSFW 或 General。')
        value = media_scope_return(value, channel)
    if not valid_return:
        value = url_for('catalog.collection_home', mode=mode)
    if channel and urlsplit(value).path.rstrip('/') != '/navigator':
        value = navigator_return(parse_qs(urlsplit(value).query)) or url_for('catalog.navigator_page', channel=channel)
    target = urlsplit(value)
    if target.path.rstrip('/') == '/navigator':
        reset = {'mode', 'cursor', 'resume_scroll', 'context', 'return_to'}
        if channel in MODE_CHANNELS and channel != mode:
            reset.add('channel')
        pairs = [(key, value) for key, value in parse_qsl(target.query, keep_blank_values=True) if key not in reset]
        if sources and not explicit_sources(MultiDict(pairs)):
            pairs.extend(('source', source) for source in sources)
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
    elif target.path.startswith('/directory/'):
        from src.flowinone.catalog.directories import KINDS
        kind = target.path.split('/')[2]
        if kind not in KINDS:
            kind = kind.split('-')[1] if kind.startswith('dir-') else 'people'
        destination = url_for('catalog.directory_page', kind=kind, mode=mode, source=sources)
    elif target.path.startswith('/home/'):
        endpoint = 'catalog.collection_directory' if target.path.endswith('/collections/') else 'catalog.collection_home'
        reset = {'mode', 'batch', 'page', 'home_resume'}
        pairs = [(key, value) for key, value in parse_qsl(target.query, keep_blank_values=True) if key not in reset]
        destination = urlunsplit(('', '', url_for(endpoint, mode=mode), urlencode(pairs), ''))
    else:
        destination = url_for('catalog.collection_home', mode=mode, source=sources)
    return redirect(destination, code=303)


@bp.get('/api/browse-mode')
def mode_state():
    response = jsonify({'mode': current_mode()})
    response.headers['Cache-Control'] = 'no-store'
    return response


def canonical_browse_url(value, *, nested=False):
    # Only rewrite structural fields. Queries, tags and folder names may literally be "h".
    if not value.startswith('/') or value.startswith('//') or '\\' in value:
        return value
    target = urlsplit(value)
    parts = target.path.split('/')
    if len(parts) >= 3:
        if parts[1] == 'home':
            parts[2] = LEGACY_MODES.get(parts[2], parts[2])
        elif parts[1] == 'collections':
            parts[2] = collection_key(parts[2])
        elif parts[1:3] == ['library', 'collections'] and len(parts) > 3:
            parts[3] = collection_key(parts[3])
        elif parts[1] == 'static':
            parts[2] = {'collection_non_h.svg': 'collection_general.svg',
                        'collection_h.svg': 'collection_nsfw.svg'}.get(parts[2], parts[2])
    path = '/'.join(parts)
    mode_key = 'browse_mode' if path.startswith('/chrome/') else 'mode'
    pairs = parse_qsl(target.query, keep_blank_values=True)
    updated = []
    for key, item in pairs:
        if key == mode_key or (key in ('channel', 'entry') and item == 'non-h'):
            item = LEGACY_MODES.get(item.strip().lower(), item)
        elif key == 'attribute':
            item = LEGACY_ATTRIBUTES.get(item, item)
        elif key == 'target' and item.startswith('collection:'):
            item = 'collection:' + collection_key(item.partition(':')[2])
        elif key == 'return_to' and not nested:
            item = canonical_browse_url(item, nested=True)
        updated.append((key, item))
    if path == target.path and pairs == updated:
        return value
    return urlunsplit(('', '', path, urlencode(updated), target.fragment))


def register_browse_modes(app):
    app.register_blueprint(bp)

    @app.before_request
    def validate_single_mode():
        if len(request.args.getlist('mode')) > 1 or len(request.form.getlist('mode')) > 1:
            abort(400, description='一次只能選擇一個瀏覽模式。')

        if request.method in ('GET', 'HEAD'):
            current = quote(request.path, safe="/:@") + '?' + request.query_string.decode('latin-1')
            destination = canonical_browse_url(current)
            if destination != current:
                return redirect(destination, code=308)

    @app.context_processor
    def mode_context():
        mode = current_mode()
        channel = current_channel()
        from src.flowinone.catalog.navigation import current_entry
        entry = current_entry()
        navigator_scope = request.endpoint == 'catalog.navigator_page' and channel in ('', 'general')
        return {'browse_mode': mode, 'browse_modes': MODES, 'browse_mode_label': MODE_LABELS[mode],
                'browse_scope_options': tuple((key, MODE_LABELS[key]) for key in MEDIA_SCOPES)
                if (not entry or entry["show_mode"]) and (navigator_scope or channel in MEDIA_CHANNELS) and mode in MEDIA_SCOPES else ()}

    @app.after_request
    def browse_cache_headers(response):
        if response.mimetype == 'text/html' or request.path.startswith('/api/catalog/'):
            response.headers['Cache-Control'] = 'no-store'
        if request.endpoint in ('catalog.navigator_page', 'catalog.album_page', 'catalog.collection_home',
                                'catalog.collection_directory', 'catalog.collection_entry'):
            response.vary.add('X-Flowinone-Fragment')
        return response
