"""Page-local browse channels, including a detail's original Navigator context."""
from urllib.parse import parse_qs, urlsplit

from flask import request
from src.flowinone.catalog.channels import CHANNEL_LABELS


def channel_for_url(value):
    target = urlsplit(value or '')
    if target.scheme or target.netloc:
        return ''
    if target.path.startswith('/watch/'):
        return 'video'
    if target.path.startswith('/albums/'):
        return 'album'
    if target.path.startswith(('/image/', '/video/', '/EAGLE_image/', '/EAGLE_video/')) or (
            target.path.startswith('/resources/') and target.path != '/resources/'):
        from .ui import safe_browse_return
        original = parse_qs(target.query).get('return_to', [''])[0]
        target = urlsplit(safe_browse_return(original) or '')
    channels = parse_qs(target.query).get('channel', [])
    if target.path == '/navigator/' and len(channels) == 1 and channels[0] in CHANNEL_LABELS:
        return channels[0]
    return ''


def current_channel():
    return channel_for_url(request.full_path.rstrip('?'))
