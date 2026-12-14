"""Match saved videos using source IDs and the video's own Eagle refresh URL."""

from collections import defaultdict

from sqlalchemy import text

from .classification import EAGLE_REFRESH_PREFIX


def eagle_video_sources(conn, work_target):
    """Index only per-origin URL evidence, excluding 404 and related-video notes."""
    rows = conn.execute(text('''
        SELECT o.id,o.original_url,w.source_url,
          CASE WHEN json_valid(n.raw_description) THEN
            CASE WHEN json_extract(n.raw_description,'$.metadata.sourceStatus') IS NOT 'http_404'
              THEN json_extract(n.raw_description,'$.metadata.url') END
          END AS refresh_url
        FROM catalog_items i CROSS JOIN catalog_origins o ON o.catalog_item_id=i.id
        LEFT JOIN catalog_metric_links l ON l.origin_id=o.id
        LEFT JOIN catalog_web_metrics w ON w.metric_key=l.metric_key
        LEFT JOIN catalog_metadata_inputs n ON n.catalog_item_id=i.id AND n.source=:refresh||o.source_key
        WHERE i.item_type='video' AND i.is_deleted=0 AND i.availability='available'
          AND o.source_kind='eagle' AND o.stale=0 AND NULLIF(o.detail_uri,'') IS NOT NULL
    '''), {'refresh': EAGLE_REFRESH_PREFIX})
    index = defaultdict(set)
    for row in rows:
        origin = work_target(row.original_url)
        metric = work_target(row.source_url) if row.source_url != row.original_url else origin
        source_keys = {target[0] for target in (origin, metric) if target and target[0].startswith('video:')}
        refresh = work_target(row.refresh_url)
        if refresh and (not source_keys or refresh[0] in source_keys):
            # A playlist or player URL can lack the work ID. If the existing
            # source already identifies a video, don't use a contradictory note.
            source_keys.add(refresh[0])
        for key in source_keys:
            index[key].add(row.id)
    return dict(index)
