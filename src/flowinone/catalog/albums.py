"""Project direct Eagle image folders as searchable album items."""

import hashlib
import json
from pathlib import Path
from urllib.parse import parse_qsl, quote, urlencode, urlsplit

from sqlalchemy import text

from src.file_handler.eagle_integration import _extract_folder_ids
from src.file_handler.paths import DEFAULT_THUMBNAIL_ROUTE, _usable_cover_thumbnail
from src.flowinone.ordering import natural_sort_key

from .query import CatalogQuery, _json
from .query_params import query_pairs
from .user_state import user_state_transaction

MANUAL_COVER_KEY = "manual_cover_item_id"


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


def _apply_cover(metadata, manual_cover):
    """Keep the synchronized default available for an immediate reset."""
    metadata.update(metadata.pop("automatic_cover", {}))
    metadata.pop(MANUAL_COVER_KEY, None)
    if manual_cover is not None:
        metadata["automatic_cover"] = {"cover_item_id": metadata["cover_item_id"],
                                       "thumbnail_ref": metadata["thumbnail_ref"]}
        metadata["cover_item_id"] = manual_cover["id"]
        metadata["thumbnail_ref"] = manual_cover["thumbnail_ref"] or DEFAULT_THUMBNAIL_ROUTE
        metadata[MANUAL_COVER_KEY] = manual_cover["id"]


def set_album_cover(database, album_id, member_id):
    """Set or clear the override and publish the thumbnail in one transaction."""
    with user_state_transaction(database) as conn:
        if not conn.connection.driver_connection.in_transaction:
            conn.exec_driver_sql("BEGIN IMMEDIATE")
        origin = conn.execute(text("""
            SELECT o.id, o.metadata_json
            FROM catalog_origins o JOIN catalog_items i ON i.id=o.catalog_item_id
            WHERE i.id=:album AND i.item_type='album' AND i.is_deleted=0
                AND o.source_kind='eagle' AND o.source_key LIKE 'folder:%' AND o.stale=0
        """), {"album": album_id}).mappings().one_or_none()
        if origin is None:
            raise LookupError("找不到這本圖集。")

        cover = None
        if member_id:
            cover = conn.execute(text("""
                SELECT i.id, i.thumbnail_ref
                FROM catalog_album_members m JOIN catalog_items i ON i.id=m.member_id
                WHERE m.album_id=:album AND i.id=:member AND i.item_type='image'
                    AND i.is_deleted=0 AND i.availability='available'
                    AND EXISTS (SELECT 1 FROM catalog_origins o WHERE o.catalog_item_id=i.id
                        AND o.source_kind='eagle' AND o.stale=0)
            """), {"album": album_id, "member": member_id}).mappings().one_or_none()
            if cover is None:
                raise ValueError("這張圖片已不在圖集中，請選擇其他圖片。")

        metadata = _json(origin["metadata_json"], {})
        _apply_cover(metadata, cover)
        serialized = json.dumps(metadata, ensure_ascii=False)
        conn.execute(text("UPDATE catalog_origins SET metadata_json=:metadata WHERE id=:id"),
                     {"metadata": serialized, "id": origin["id"]})
        conn.execute(text("UPDATE catalog_items SET metadata_json=:metadata, thumbnail_ref=:ref WHERE id=:id"),
                     {"metadata": serialized, "ref": metadata["thumbnail_ref"], "id": album_id})
    return metadata.get(MANUAL_COVER_KEY)


def sync_albums(sync, conn, *, folders, library, library_path, scan_id, full_rescan=False, affected_only=False):
    """Use one local image scan, never one Eagle request per folder.

    Full sync runs on a verified snapshot. For removals, pass affected_only
    with just the relevant folders to rebuild from their existing members.
    Folders without direct images get no album item.
    """
    # Serialize the read of manual selections with Web's cover writes.
    if not conn.connection.driver_connection.in_transaction:
        conn.exec_driver_sql("BEGIN IMMEDIATE")
    prefix = album_source_key(library, "")
    # A verified removal can only shrink existing albums. Read their indexed
    # members instead of scanning every Eagle origin on the request thread.
    params = {"prefix": prefix + "%", "scan": scan_id}
    keys = "source_key LIKE :prefix"
    origin_table = "catalog_origins o"
    scope = "o.last_seen_at=:scan"
    if affected_only:
        params["keys"] = json.dumps([prefix + key for key in folders])
        # Drive lookups from the handful of affected keys. With an IN list
        # SQLite may instead walk every active origin in the source.
        keys = "source_key=selected.value AND stale=0"
        origin_table = """(SELECT DISTINCT member_id FROM json_each(:album_ids) selected
            CROSS JOIN catalog_album_members WHERE album_id=selected.value) members
            CROSS JOIN catalog_origins o"""
        scope = "o.catalog_item_id=members.member_id"
    existing = {row["source_key"][len(prefix):]: (row["catalog_item_id"], _json(row["metadata_json"], {}))
                for row in conn.execute(text(
        "SELECT source_key,catalog_item_id,metadata_json FROM "
        + ("json_each(:keys) selected CROSS JOIN " if affected_only else "")
        + f"catalog_origins WHERE source_kind='eagle' AND {keys}"
    ), params).mappings()}
    if affected_only:
        if not existing:
            return 0
        params['album_ids'] = json.dumps([row[0] for row in existing.values()])
    groups = {}
    eagle_cover_ids = {folder["cover_id"] for folder in folders.values() if folder.get("cover_id")}
    library_root = Path(library_path).expanduser().resolve() if library_path and eagle_cover_ids else None
    eagle_covers = {}
    rows = conn.execute(text(f"""
        SELECT i.id,i.item_type,i.title,i.thumbnail_ref,i.captured_at,o.source_key,o.metadata_json,
               (SELECT GROUP_CONCAT(name,char(31)) FROM (
                   SELECT DISTINCT t.name FROM catalog_tags t JOIN catalog_item_tags it
                   ON it.tag_id=t.id WHERE it.catalog_item_id=i.id ORDER BY t.name
               )) AS tags
        FROM {origin_table} JOIN catalog_items i ON i.id=o.catalog_item_id
        WHERE o.source_kind='eagle' AND {scope} AND o.stale=0 AND i.item_type IN ('image','video')
    """), params).mappings()
    for row in rows:
        if (row["source_key"] in eagle_cover_ids and row["item_type"] == "image" and library_root
                and _usable_cover_thumbnail(row["thumbnail_ref"], library_root)):
            # Eagle retains its explicit cover if the image moves to another folder.
            eagle_covers[row["source_key"]] = row
        metadata = _json(row["metadata_json"], {})
        for folder_id in _extract_folder_ids(metadata.get("folders")):
            if folder_id not in folders:
                continue
            group = groups.setdefault(folder_id, {"count": 0, "cover": None, "tags": set(), "captured": row["captured_at"], "members": []})
            group['members'].append(row['id'])
            group["count"] += row['item_type'] == 'image'
            group["tags"].update(filter(None, str(row["tags"] or "").split("\x1f")))
            if row['item_type'] == 'image':
                automatic = group["cover"]
                if automatic is None or (natural_sort_key(row["title"]), row["source_key"]) < (
                    natural_sort_key(automatic["title"]), automatic["source_key"],
                ):
                    group["cover"] = row
                if folder_id in existing and row['id'] == existing[folder_id][1].get(MANUAL_COVER_KEY):
                    group["manual_cover"] = row
            group["captured"] = min(group["captured"] or "", row["captured_at"] or "")

    for folder_id, group in groups.items():
        if not group['count']:
            continue
        folder = folders[folder_id]
        cover = eagle_covers.get(folder.get("cover_id")) or group["cover"]
        title = str(folder.get("name") or folder_id)
        description = str(folder.get("description") or "")
        thumbnail = cover["thumbnail_ref"] or DEFAULT_THUMBNAIL_ROUTE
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
        _apply_cover(metadata, group.get("manual_cover"))
        source_key = album_source_key(library, folder_id)
        previous_id, previous_metadata = existing.get(folder_id, (None, {}))
        if not full_rescan and previous_id and previous_metadata == metadata:
            conn.execute(text("UPDATE catalog_origins SET stale=0,last_seen_at=:scan WHERE source_kind='eagle' AND source_key=:key"), {"scan": scan_id, "key": source_key})
            conn.execute(text("UPDATE catalog_items SET is_deleted=0,availability='available' WHERE id=:id AND (is_deleted IS NOT 0 OR availability IS NOT 'available')"), {"id": previous_id})
            _members(conn, previous_id, group['members'])
            continue
        if previous_id:
            conn.execute(text("DELETE FROM catalog_item_tags WHERE catalog_item_id=:id AND source='eagle_folder_member'"), {"id": previous_id})
        album_id = sync._upsert(
            conn, identity_key=f"eagle-folder:{library}:{folder_id}", source_kind="eagle",
            source_key=source_key, item_type="album", title=title, description=description,
            thumbnail_ref=metadata["thumbnail_ref"], detail_uri=album_content_uri(library, folder_id),
            tags=[(tag, "eagle_folder_member") for tag in sorted(group["tags"])],
            captured_at=group["captured"], metadata=metadata, prefer=True,
            seen_at=scan_id, content_fingerprint=fingerprint,
        )
        _members(conn, album_id, group['members'])
    if affected_only:
        for key, (album_id, _) in existing.items():
            if not groups.get(key, {}).get("count"):
                _members(conn, album_id, [])
                retire_origin(conn, prefix + key)
        return sum(bool(group["count"]) for group in groups.values())
    # A completed snapshot may have removed every image from a former album.
    conn.execute(text("""DELETE FROM catalog_album_members WHERE album_id IN (
        SELECT catalog_item_id FROM catalog_origins WHERE source_kind='eagle'
        AND source_key LIKE 'folder:%' AND last_seen_at<>:scan)"""), {'scan': scan_id})
    return sum(bool(group['count']) for group in groups.values())


def retire_origin(conn, key):
    item = conn.scalar(text("""SELECT catalog_item_id FROM catalog_origins
        WHERE source_kind='eagle' AND source_key=:key"""), {"key": key})
    conn.execute(text("""UPDATE catalog_origins SET stale=1 WHERE source_kind='eagle'
        AND source_key=:key"""), {"key": key})
    conn.execute(text("""UPDATE catalog_items SET is_deleted=1, availability='missing'
        WHERE id=:item AND NOT EXISTS (SELECT 1 FROM catalog_origins
            WHERE catalog_item_id=:item AND stale=0)"""), {"item": item})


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


def visible_folder_albums(database, folder_ids, mode):
    return {key: item_id for key, (item_id, _) in folder_album_targets(database, folder_ids, mode).items()}


def folder_album_targets(database, folder_ids, mode=None):
    """Resolve visible albums and their individual reader modes in one batch."""
    from .browse import CatalogService
    from .folders import eagle_folders

    if not folder_ids:
        return {}
    library, folders = eagle_folders(database)
    keys = {album_source_key(library, key): key for key in folder_ids if key in folders}
    if not keys:
        return {}
    scope = CatalogQuery.create(channel='album', sources=('eagle',), mode=mode)
    selected, params = CatalogService(database).membership_query(scope)
    with database.engine.connect() as conn:
        rows = conn.execute(text(f"""
            SELECT o.source_key, o.catalog_item_id, i.browse_mode
            FROM catalog_origins o JOIN ({selected}) visible ON visible.id=o.catalog_item_id
            JOIN catalog_items i ON i.id=o.catalog_item_id
            WHERE o.source_kind='eagle' AND o.stale=0
              AND o.source_key IN (SELECT value FROM json_each(:folder_keys))
        """), {**params, 'folder_keys': json.dumps(list(keys))})
        return {keys[key]: (item_id, item_mode) for key, item_id, item_mode in rows}
