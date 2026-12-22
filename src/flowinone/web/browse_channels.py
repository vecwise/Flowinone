"""Page-local browse channels, including a detail's original Navigator context."""
from urllib.parse import parse_qs, urlsplit

from src.flowinone.web.browse_urls import safe_browse_return
from flask import request, url_for
from src.flowinone.catalog.channels import CHANNEL_LABELS, MEDIA_CHANNELS


VIDEO_WATCH_ENDPOINTS = frozenset({'catalog.video_watch', 'media.view_video', 'eagle.view_eagle_video'})


def navigator_return(args):
    return safe_browse_return(args.get('return_to', [''])[0])


def channel_for_url(value):
    target = urlsplit(value or '')
    if target.scheme or target.netloc:
        return ''
    if target.path.startswith(('/watch/', '/video/', '/EAGLE_video/')):
        args = parse_qs(target.query)
        original = urlsplit(navigator_return(args) or '')
        original_args = parse_qs(original.query)
        mode = args.get('mode', original_args.get('mode', []))
        return 'music' if mode == ['music'] or original_args.get('channel') == ['music'] else 'video'
    if target.path.startswith(('/view/', '/image/', '/EAGLE_image/')) or (
            target.path.startswith('/resources/') and target.path != '/resources/'):
        target = urlsplit(navigator_return(parse_qs(target.query)) or '')
    params = parse_qs(target.query)
    if target.path.startswith('/albums/'):
        if params.get('mode') == ['music']:
            return 'music'
        return 'album'
    channels = params.get('channel', [])
    if target.path in ('/navigator', '/navigator/') and len(channels) == 1 and channels[0] in CHANNEL_LABELS:
        if (channels[0] in MEDIA_CHANNELS and params.get('mode') == ['music']
                and params.get('album_reading', [''])[0] not in ('1', 'true', 'yes')):
            return 'music'
        return channels[0]
    return ''


def current_channel():
    return channel_for_url(request.full_path.rstrip('?'))


def media_scope_return(value, channel):
    """Change a media list in place, or return to its list from a specific work."""
    target = urlsplit(value)
    params = parse_qs(target.query)
    if target.path.rstrip('/') != '/navigator' or params.get('album_reading', [''])[0] in ('1', 'true', 'yes'):
        value = navigator_return(params)
        target = urlsplit(value or '')
        params = parse_qs(target.query)
    if (target.path.rstrip('/') == '/navigator' and params.get('channel') == [channel]
            and params.get('album_reading', [''])[0] not in ('1', 'true', 'yes')):
        return value
    return url_for('catalog.navigator_page', channel=channel)
