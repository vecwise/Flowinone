"""Pure work identifiers for media matching, independent of download eligibility."""
import re
from string import ascii_letters, digits
from urllib.parse import parse_qs, quote, urlsplit

from .providers import PROFILE
from .urls import matches_web_origin


WATCH_HOSTS = {'youtube.com', 'www.youtube.com', 'm.youtube.com', 'music.youtube.com'}
SHORT_HOSTS = {'youtu.be', 'www.youtu.be'}
EMBED_HOSTS = {'youtube-nocookie.com', 'www.youtube-nocookie.com'}
HOSTS = WATCH_HOSTS | SHORT_HOSTS | EMBED_HOSTS
VIDEO_ID = re.compile(r'[A-Za-z0-9_-]{11}')


def youtube_url(url):
    try:
        parsed = urlsplit(url)
        host = (parsed.hostname or '').lower()
        valid = matches_web_origin(parsed, HOSTS)
        query = parse_qs(parsed.query, keep_blank_values=True)
        ident = ''
        if host in WATCH_HOSTS and parsed.path.rstrip('/') == '/watch':
            values = query.get('v', [])
            if len(values) == 1: ident = values[0]
        elif host in SHORT_HOSTS:
            ident = parsed.path.strip('/') if parsed.path.count('/') <= 2 else ''
        elif host in WATCH_HOSTS | EMBED_HOSTS:
            match = re.fullmatch(r'/(?:shorts|embed)/([A-Za-z0-9_-]{11})/?', parsed.path)
            if match: ident = match[1]
        valid = valid and VIDEO_ID.fullmatch(ident)
    except (TypeError, ValueError):
        valid = False
    if not valid:
        raise ValueError('YouTube 僅支援有效 ID 的單支公開影片；播放清單、頻道與搜尋頁一律略過')
    # A watch page with playlist context still denotes only this one video.
    return 'https://www.youtube.com/watch?v=' + ident


_GALLERY_HOSTS = set(PROFILE.get('photo_hosts', ()))
_GALLERY_ID = re.compile(r'[a-f0-9]{13}', re.IGNORECASE)
_GALLERY_PATH = re.compile(r'/photo/([a-f0-9]{13})(?:/\d+)?/?|/photo/id-([a-f0-9]{13})\.html/?', re.IGNORECASE)
_IMAGE_PATH = re.compile(r'/photos2?/([a-f0-9]{13})/[^/]+', re.IGNORECASE)
_COMIC_PATH = re.compile(r'/photos-(?:index|slide|gallery)-aid-([0-9]+)\.html/?')


def photo_gallery_id(url, *, include_image_sources=False):
    if not url:
        return None
    try:
        page = urlsplit(url)
        if (page.scheme not in {'http', 'https'} or page.username is not None
                or page.password is not None or page.port not in {None, 80, 443}):
            return None
    except ValueError:
        return None
    if page.hostname in _GALLERY_HOSTS:
        if match := _GALLERY_PATH.fullmatch(page.path):
            return (match[1] or match[2]).lower()
        if include_image_sources and page.path == '/photoShow.php':
            ids = parse_qs(page.query, keep_blank_values=True).get('id', [])
            if len(ids) == 1 and _GALLERY_ID.fullmatch(ids[0]):
                return ids[0].lower()
    if include_image_sources and page.hostname == PROFILE.get('image_host', ''):
        if match := _IMAGE_PATH.fullmatch(page.path):
            return match[1].lower()
    return None


def comic_gallery_id(url):
    if not isinstance(url, str):
        return None
    try:
        page = urlsplit(url)
        if (page.scheme in {'http', 'https'} and page.username is None and page.password is None
                and page.port in {None, 80, 443} and (page.hostname or '').removeprefix('www.') == PROFILE.get('comic_host')
                and (match := _COMIC_PATH.fullmatch(page.path))):
            return match[1]
    except ValueError:
        pass
    return None


_VIDEO_PATHS = {host: re.compile(pattern) for host, pattern in PROFILE.get('video_paths', {}).items()}


def video_work_id(page):
    host = (page.hostname or '').removeprefix('www.')
    host = PROFILE.get('video_aliases', {}).get(host, host)
    pattern = _VIDEO_PATHS.get(host)
    if (pattern is None or page.scheme not in {'http', 'https'} or page.username is not None
            or page.password is not None or page.port not in {None, 80, 443}):
        return None
    if match := pattern.fullmatch(page.path):
        return host, next(value for value in match.groups() if value)
    return None


_PATH_ESCAPE = re.compile(r'%([0-9a-fA-F]{2})')
_UNRESERVED = frozenset(ascii_letters + digits + '-._~')
YOUTUBE_DOMAINS = tuple(sorted({host.removeprefix("www.") for host in HOSTS}))


def _path_escape(match):
    character = chr(int(match[1], 16))
    return character if character in _UNRESERVED else match[0].upper()


def work_target(url, fallback=None):
    if not isinstance(url, str):
        return None
    try:
        parts = urlsplit(url)
        if (parts.scheme not in {'http', 'https'} or not parts.hostname or parts.username is not None
                or parts.password is not None or parts.port not in {None, 80, 443}):
            return None
        if parts.hostname in HOSTS:
            try:
                canonical = youtube_url(url)
            except ValueError:
                live = re.fullmatch(r'/live/([A-Za-z0-9_-]{11})/?', parts.path)
                if not live or parts.hostname not in WATCH_HOSTS:
                    return None
                canonical = 'https://www.youtube.com/watch?v=' + live[1]
            return 'youtube:' + canonical.rsplit('=', 1)[1], 'youtube', canonical
        if gallery_id := photo_gallery_id(url):
            return f"{PROFILE['photo_key']}:{gallery_id}", parts.hostname, url
        if gallery_id := comic_gallery_id(url):
            return f"{PROFILE['comic_key']}:{gallery_id}", parts.hostname, url
        # Normalize Unicode and equivalent escapes without decoding separators
        # such as %2F, which can identify a different resource from a raw slash.
        path = quote(parts.path, safe="/%:@!$&'()*+,;=")
        parts = parts._replace(path=_PATH_ESCAPE.sub(_path_escape, path))
        if video := video_work_id(parts):
            host, video_id = video
            return f'video:{host}:{video_id}', host, parts.geturl()
        host = parts.hostname.removeprefix('www.')
        if host == PROFILE.get('gallery_host') and (match := re.fullmatch(r'/galleries/[^/]*-([0-9]+)/?', path)):
            return PROFILE['gallery_key'] + ':' + match[1], host, parts.geturl()
        if host in PROFILE.get('view_hosts', ()):
            values = parse_qs(parts.query, keep_blank_values=True).get('viewkey', [])
            embed = re.fullmatch(r'/embed/([A-Za-z0-9_-]+)/?', path)
            if embed and not values:
                values = [embed[1]]
            if ((embed or path == '/view_video.php') and len(values) == 1
                    and re.fullmatch(r'[A-Za-z0-9_-]+', values[0])):
                return 'video:' + PROFILE['view_host'] + ':' + values[0].casefold(), PROFILE['view_host'], parts.geturl()
            return None
        target = fallback(parts.geturl()) if fallback else None
    except ValueError:
        return None
    if target:
        page = urlsplit(target[2])
        if page.path not in ('', '/') or page.query:
            return target
    return None
