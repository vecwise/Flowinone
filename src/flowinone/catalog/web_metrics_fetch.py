"""Bounded website adapters for public, explicitly reported view counts."""
from __future__ import annotations

import json
from urllib.parse import urlsplit

from bs4 import BeautifulSoup

from src.allinone_core.providers import PROFILE
from src.file_handler.thumbnails.http import DomainRateLimiter, SafeHTTPClient, MAX_HTML_BYTES
from src.file_handler.thumbnails.urls import validate_public_http_url
from .web_metrics import count_value, website_target

_HTTP = SafeHTTPClient(DomainRateLimiter(interval_seconds=2))
_VIDEO_HOSTS = {'youtube.com', 'youtu.be', *PROFILE.get('video_metrics', ())}


def jsonld_views(html, url):
    """Only the page's work node, excluding related-item and publisher counts."""
    soup = BeautifulSoup(html, 'html.parser')
    target = website_target(url)
    work_nodes = []
    for script in soup.select('script[type="application/ld+json"]'):
        try:
            data = json.loads(script.string or script.get_text())
        except (ValueError, TypeError):
            continue
        nodes = data if isinstance(data, list) else [data]
        for root in nodes:
            if not isinstance(root, dict):
                continue
            candidates = root.get('@graph', [root])
            if not isinstance(candidates, list):
                continue
            for node in candidates:
                if not isinstance(node, dict):
                    continue
                types = node.get('@type', [])
                types = [types] if isinstance(types, str) else types
                if not isinstance(types, list) or not set(types) & {'VideoObject', 'ImageGallery', 'Article', 'ImageObject', 'CreativeWork'}:
                    continue
                work_nodes.append(node)
    for node in work_nodes:
        declared = node.get('url') or node.get('mainEntityOfPage') or node.get('@id')
        if isinstance(declared, dict):
            declared = declared.get('@id')
        declared_target = website_target(declared) if declared else None
        if declared and (not declared_target or not target or declared_target[0] != target[0]):
            continue
        if not declared and len(work_nodes) != 1:
            continue
        stats = node.get('interactionStatistic', [])
        stats = [stats] if isinstance(stats, dict) else stats
        if not isinstance(stats, list):
            continue
        for stat in stats:
            if not isinstance(stat, dict):
                continue
            action = stat.get('interactionType')
            action = action.get('@type') if isinstance(action, dict) else action
            if isinstance(action, str) and action.rsplit('/', 1)[-1] in {'WatchAction', 'ViewAction'}:
                count = count_value(stat.get('userInteractionCount'))
                if count is not None:
                    return count
    return None


def fetch_views(url):
    """Never download media or use private browser cookies."""
    validate_public_http_url(url)
    host = (urlsplit(url).hostname or '').removeprefix('www.')
    if host in _VIDEO_HOSTS:
        import yt_dlp
        with _HTTP.limiter.slot(url):
            with yt_dlp.YoutubeDL({
                'quiet': True, 'no_warnings': True, 'skip_download': True,
                'noplaylist': True, 'socket_timeout': 15, 'retries': 1,
                'extractor_retries': 1, 'ignore_no_formats_error': True,
                'cachedir': False, 'proxy': '',
            }) as downloader:
                info = downloader.extract_info(url, download=False) or {}
        return count_value(info.get('view_count')), 'yt_dlp'
    payload, _, final_url = _HTTP.fetch_bytes(url, max_bytes=MAX_HTML_BYTES,
        accept='text/html,application/xhtml+xml', allow_truncated=True)
    original, final = website_target(url), website_target(final_url)
    if not original or not final or original[0] != final[0]:
        return None, 'web_jsonld'
    html = payload.decode('utf-8', errors='replace')
    if host == PROFILE.get('gallery_host') and urlsplit(url).path.startswith('/galleries/'):
        # The gallery header counter; related gallery cards have other selectors.
        node = BeautifulSoup(html, 'html.parser').select_one('.info-views')
        if node:
            value = node.get_text(strip=True).removeprefix('Views:').strip()
            return count_value(value), 'web_' + PROFILE['gallery_key']
    return jsonld_views(html, url), 'web_jsonld'
