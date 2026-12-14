"""Resolve the playback option for a Catalog video."""

from flask import url_for

from src.flowinone.web.ui_variants import ui_href

from .site_domains import site_domain_from_url
from .web_metrics import website_target


def video_option(item, mode):
    if item.get('media_uri'):
        source = url_for('catalog.catalog_video_playback', item_id=item['id'],
                         source=item['launch_source'], mode=mode, channel='music' if mode == 'music' else 'video')
        original = item.get('original_uri') or item.get('original_url')
        return {'source': source, 'embed': '', 'original': original if site_domain_from_url(original) else None,
                'label': '站內播放'}
    original = item.get('original_uri')
    target = website_target(original)
    if target and target[1] == 'youtube':
        video_id = target[0].partition(':')[2]
        return {'source': '', 'embed': f'https://www.youtube-nocookie.com/embed/{video_id}',
                'original': original, 'label': 'YouTube 播放'}
    original = original if site_domain_from_url(original) else None
    return {'source': '', 'embed': '', 'original': original,
            'label': '原站播放' if original else '影片詳情'}


def video_watch_url(item_id, mode, return_to, *, sources=None):
    return ui_href(url_for('catalog.video_watch', item_id=item_id,
                           mode=mode or None, source=sources, return_to=return_to or None))
