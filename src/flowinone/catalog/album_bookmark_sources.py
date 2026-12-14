"""Recognize an Eagle album whose pages retain the source gallery ID."""

from collections import defaultdict
from itertools import groupby
from operator import attrgetter
from sqlalchemy import text

from src.allinone_core.providers import PROFILE
from src.allinone_core.works import comic_gallery_id, photo_gallery_id


def _gallery_members(conn, candidates, url, pattern, annotation_join=''):
    return conn.execute(text(f'''
        WITH candidates AS MATERIALIZED ({candidates})
        SELECT m.album_id,{url} AS url
        FROM candidates c CROSS JOIN catalog_album_members m ON m.album_id=c.album_id
        CROSS JOIN catalog_items i ON i.id=m.member_id AND i.item_type='image'
                                  AND i.is_deleted=0 AND i.availability='available'
        LEFT JOIN catalog_origins o ON o.catalog_item_id=i.id AND o.source_kind='eagle' AND o.stale=0
        {annotation_join}
        ORDER BY m.album_id
    '''), {'pattern': pattern})


def eagle_album_sources(conn, platform):
    """Index only folders whose available image members agree on one gallery."""
    if platform == PROFILE.get('photo_key'):
        rows = _gallery_members(conn, '''
            SELECT DISTINCT m.album_id
            FROM catalog_origins o JOIN catalog_album_members m ON m.member_id=o.catalog_item_id
            WHERE o.source_kind='eagle' AND o.stale=0 AND o.original_url LIKE :pattern
        ''', 'o.original_url', '%://%' + platform + '.%')

        def image_gallery(url):
            return photo_gallery_id(url, include_image_sources=True)
    else:
        rows = _gallery_members(conn, '''
            SELECT DISTINCT m.album_id FROM catalog_metadata_inputs n
            JOIN catalog_album_members m ON m.member_id=n.catalog_item_id
            WHERE n.source LIKE 'eagle:%' AND n.raw_description LIKE :pattern
        ''', "CASE WHEN json_valid(n.raw_description) THEN json_extract(n.raw_description,'$.source') END", '%' + PROFILE['comic_host'] + '%', '''
            LEFT JOIN catalog_metadata_inputs n ON n.catalog_item_id=i.id AND n.source='eagle:'||o.source_key
        ''')
        image_gallery = comic_gallery_id

    result = defaultdict(set)
    for album_id, members in groupby(rows, key=attrgetter('album_id')):
        ids = {image_gallery(row.url) for row in members}
        if len(ids) == 1 and (gallery_id := ids.pop()):
            result[gallery_id].add(album_id)
    return dict(result)
