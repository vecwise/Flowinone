"""Project direct Eagle image folders as searchable album items."""

import hashlib
import json
from urllib.parse import parse_qsl, quote, urlencode, urlsplit

from sqlalchemy import text

from src.file_handler.eagle_integration import _extract_folder_ids
from src.flowinone.ordering import natural_sort_key

from .query import CatalogQuery, _json
from .query_params import query_pairs


def album_source_key(library, folder_id):
    return f"folder:{library}:{folder_id}"


def album_content_query(library, folder_id, *, sources=("eagle",), mode="", item_type=""):
    return CatalogQuery.create(
        channel="album", album_reading=True, target=f"eagle_folder:{library}:{folder_id}",
        sources=sources, mode=mode, item_type=item_type, sort="page_order",
    )


def album_content_uri(library, folder_id):
    return "/navigator/?" + urlencode(query_pairs(album_content_query(library, folder_id)))


def album_detail_link(item, query, *, return_to=None):
    if item.get('is_eagle_album'):
        pairs = [(key, value) for key, value in parse_qsl(urlsplit(item['launch_uri']).query) if key != 'return_to']
    else:
        pairs = query_pairs(CatalogQuery.create(channel='album', mode=query.mode,
                                               sources=query.sources, archive=query.archive))
    if return_to and len(return_to) <= 4000:
        pairs.append(('return_to', return_to))
    return album_page_path(item['id']) + '?' + urlencode(pairs)


def album_page_path(item_id):
    return f"/albums/{quote(item_id, safe='')}/"


def sync_albums(sync, conn, *, folders, library, scan_id, full_rescan=False):
    """Use one local image scan, never one Eagle request per folder.

    Run only after the complete asset snapshot has been verified. Membership
    stays in asset origins; folders without direct images get no album item.
    """
    groups = {}
    rows = conn.execute(text("""
        SELECT i.id,i.item_type,i.title,i.thumbnail_ref,i.captured_at,o.source_key,o.metadata_json,
               (SELECT GROUP_CONCAT(name,char(31)) FROM (
                   SELECT DISTINCT t.name FROM catalog_tags t JOIN catalog_item_tags it
                   ON it.tag_id=t.id WHERE it.catalog_item_id=i.id ORDER BY t.name
               )) AS tags
        FROM catalog_origins o JOIN catalog_items i ON i.id=o.catalog_item_id
        WHERE o.source_kind='eagle' AND o.last_seen_at=:scan AND o.stale=0 AND i.item_type IN ('image','video')
    """), {"scan": scan_id}).mappings()
    for row in rows:
        metadata = _json(row["metadata_json"], {})
        for folder_id in _extract_folder_ids(metadata.get("folders")):
            if folder_id not in folders:
                continue
            group = groups.setdefault(folder_id, {"count": 0, "cover": None, "tags": set(), "captured": row["captured_at"], "members": []})
            group['members'].append(row['id'])
            group["count"] += row['item_type'] == 'image'
            group["tags"].update(filter(None, str(row["tags"] or "").split("\x1f")))
            if row['item_type'] == 'image' and (group['cover'] is None or (natural_sort_key(row["title"]), row["source_key"]) < (natural_sort_key(group["cover"]["title"]), group["cover"]["source_key"])):
                group["cover"] = row
            group["captured"] = min(group["captured"] or "", row["captured_at"] or "")

    existing = {row["source_key"]: dict(row) for row in conn.execute(text(
        "SELECT source_key,catalog_item_id,metadata_json FROM catalog_origins "
        "WHERE source_kind='eagle' AND source_key LIKE 'folder:%'"
    )).mappings()}
    for folder_id, group in groups.items():
        if not group['count']:
            continue
        folder, cover = folders[folder_id], group["cover"]
        title = str(folder.get("name") or folder_id)
        description = str(folder.get("description") or "")
        thumbnail = cover["thumbnail_ref"] or "/static/default_thumbnail.svg"
        metadata = {
            "source_object": "folder", "library_signature": library, "folder_id": folder_id,
            "parent_id": folder.get("parent_id"), "image_count": group["count"],
            "cover_item_id": cover["id"], "thumbnail_ref": thumbnail,
            "classification_version": 3,
        }
        fingerprint = hashlib.sha256(json.dumps(
            [title, description, metadata, sorted(group["tags"])], ensure_ascii=False, sort_keys=True,
        ).encode()).hexdigest()
        metadata["source_fingerprint"] = fingerprint
        source_key = album_source_key(library, folder_id)
        previous = existing.get(source_key)
        if not full_rescan and previous and _json(previous["metadata_json"], {}).get("source_fingerprint") == fingerprint:
            conn.execute(text("UPDATE catalog_origins SET stale=0,last_seen_at=:scan WHERE source_kind='eagle' AND source_key=:key"), {"scan": scan_id, "key": source_key})
            conn.execute(text("UPDATE catalog_items SET is_deleted=0,availability='available' WHERE id=:id AND (is_deleted IS NOT 0 OR availability IS NOT 'available')"), {"id": previous["catalog_item_id"]})
            _members(conn, previous['catalog_item_id'], group['members'])
            continue
        if previous:
            conn.execute(text("DELETE FROM catalog_item_tags WHERE catalog_item_id=:id AND source='eagle_folder_member'"), {"id": previous["catalog_item_id"]})
        album_id = sync._upsert(
            conn, identity_key=f"eagle-folder:{library}:{folder_id}", source_kind="eagle",
            source_key=source_key, item_type="album", title=title, description=description,
            thumbnail_ref=thumbnail, detail_uri=album_content_uri(library, folder_id),
            tags=[(tag, "eagle_folder_member") for tag in sorted(group["tags"])],
            captured_at=group["captured"], metadata=metadata, prefer=True,
            seen_at=scan_id, content_fingerprint=fingerprint,
        )
        _members(conn, album_id, group['members'])
    # A completed snapshot may have removed every image from a former album.
    conn.execute(text("""DELETE FROM catalog_album_members WHERE album_id IN (
        SELECT catalog_item_id FROM catalog_origins WHERE source_kind='eagle'
        AND source_key LIKE 'folder:%' AND last_seen_at<>:scan)"""), {'scan': scan_id})
    return sum(bool(group['count']) for group in groups.values())


def _members(conn, album_id, members):
    previous = set(conn.execute(text(
        'SELECT member_id FROM catalog_album_members WHERE album_id=:id'
    ), {'id': album_id}).scalars())
    current = set(members)
    removed = previous - current
    added = current - previous
    if removed:
        conn.execute(text('DELETE FROM catalog_album_members WHERE album_id=:album AND member_id=:member'),
                     [{'album': album_id, 'member': item_id} for item_id in sorted(removed)])
    if added:
        conn.execute(text('INSERT INTO catalog_album_members VALUES(:album,:member)'),
                     [{'album': album_id, 'member': item_id} for item_id in sorted(added)])
    from .web_metrics import bind_album
    bind_album(conn, album_id)
