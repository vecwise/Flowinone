"""Authoritative, profile-scoped Chrome projection and post-commit cache GC.

Only a validated complete snapshot can remove sources. Content survives while
another bookmark or independent origin references it. URL collisions are held;
this module never merges or splits existing content rows.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import uuid
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from sqlalchemy import text

from .identity import origin_key, reconcile_bound_bookmarks, stable_id, write_origins
from .node_fingerprint import SNAPSHOT_FIELDS, record_snapshot_fields, snapshot_fingerprint
from src.flowinone.catalog.fts import CatalogSearchIndex
from src.flowinone.resource_library.canonical import classify_resource, normalize_resource_url, normalize_tag
from src.flowinone.resource_library.fts import ResourceSearchIndex
from src.flowinone.resource_library.models import Resource, utc_now_text


def mirror_enabled(conn, source_path: str | None = None) -> bool:
    if not conn.execute(text("SELECT 1 FROM pragma_table_info('bookmark_sources') WHERE name='sync_mode'")).scalar():
        return False
    sql = "SELECT 1 FROM bookmark_sources WHERE sync_mode='mirror'"
    params = {}
    if source_path:
        sql += " AND bookmark_path=:path"
        params['path'] = str(Path(source_path).expanduser().resolve())
    return bool(conn.execute(text(sql + " LIMIT 1"), params).scalar())


def mirror_source(conn, source_path):
    if not mirror_enabled(conn, source_path):
        return None
    return conn.execute(text("""
        SELECT * FROM bookmark_sources WHERE sync_mode='mirror' AND bookmark_path=:path
    """), {'path': str(Path(source_path).expanduser().resolve())}).mappings().one_or_none()


def _rows(conn, sql, params=None):
    return [dict(r) for r in conn.execute(text(sql), params or {}).mappings()]


def _canonical(url):
    try:
        return normalize_resource_url(url)
    except ValueError:
        return None


def _drop_binding(conn, binding):
    key = origin_key(binding['id'])
    conn.execute(text("DELETE FROM catalog_origins WHERE source_kind='bookmarks' AND source_key=:key"), {'key':key})
    conn.execute(text("""
        DELETE FROM resource_origins
        WHERE resource_id=:resource AND source='chrome_json' AND source_key=:key
    """), {'resource': binding['resource_id'], 'key': key})
    conn.execute(text("DELETE FROM bookmark_url_history WHERE binding_id=:id"), binding)
    conn.execute(text("DELETE FROM bookmark_bindings WHERE id=:id"), binding)


def _remove_unreferenced(conn, catalog_ids, resource_ids):
    """Resources projections aren't independent origins of their own import."""
    deleted_resources, deleted_catalog = [], []
    resource_search = ResourceSearchIndex(conn)
    for rid in sorted(resource_ids):
        if conn.execute(text("SELECT 1 FROM bookmark_bindings WHERE resource_id=:id LIMIT 1"), {'id':rid}).scalar():
            continue
        if conn.execute(text("SELECT 1 FROM resource_origins WHERE resource_id=:id LIMIT 1"), {'id':rid}).scalar():
            continue
        projections = _rows(conn, "SELECT catalog_item_id FROM catalog_origins WHERE source_kind='resources' AND source_key=:id", {'id':rid})
        independent = False
        for p in projections:
            if conn.execute(text("""SELECT 1 FROM catalog_origins WHERE catalog_item_id=:cid AND stale=0
                AND NOT(source_kind='resources' AND source_key=:rid) LIMIT 1"""), {'cid':p['catalog_item_id'],'rid':rid}).scalar():
                independent = True
        if independent:
            continue
        conn.execute(text("DELETE FROM catalog_origins WHERE source_kind='resources' AND source_key=:id"), {'id':rid})
        resource_search.delete(rid)
        conn.execute(text("DELETE FROM resources WHERE id=:id"), {'id':rid})
        deleted_resources.append(rid)
        catalog_ids.update(p['catalog_item_id'] for p in projections)
    for cid in sorted(catalog_ids):
        if conn.execute(text("SELECT 1 FROM bookmark_bindings WHERE catalog_item_id=:id LIMIT 1"), {'id':cid}).scalar():
            continue
        if conn.execute(text("SELECT 1 FROM catalog_origins WHERE catalog_item_id=:id AND stale=0 LIMIT 1"), {'id':cid}).scalar():
            continue
        CatalogSearchIndex(conn).delete(cid)
        conn.execute(text("DELETE FROM catalog_items WHERE id=:id"), {'id':cid})
        deleted_catalog.append(cid)
    return deleted_catalog, deleted_resources


def _create_pair(conn, record, canonical, now):
    hashed = hashlib.sha256(canonical.encode()).hexdigest()
    rid = conn.execute(text("SELECT id FROM resources WHERE url_hash=:hash"), {'hash':hashed}).scalar()
    if not rid:
        rid = uuid.uuid4().hex
        kind, platform = classify_resource(canonical)
        conn.execute(Resource.__table__.insert().values(id=rid,original_url=record['url'],canonical_url=canonical,
            url_hash=hashed,title=record['title'],source_type=kind,source_platform=platform,
            domain=urlsplit(canonical).hostname,captured_at=record.get('captured_at') or now))
        ResourceSearchIndex(conn).insert(rid, title=record['title'])
    cid = conn.execute(text("SELECT id FROM catalog_items WHERE identity_key=:key"), {'key':'url:'+hashed}).scalar()
    if not cid:
        cid = conn.execute(text("SELECT catalog_item_id FROM catalog_origins WHERE source_kind='resources' AND source_key=:id"), {'id':rid}).scalar()
    if not cid:
        cid = uuid.uuid4().hex
        kind, _ = classify_resource(canonical)
        conn.execute(text("""INSERT INTO catalog_items(id,identity_key,item_type,title,original_url,primary_detail_uri,indexed_at)
            VALUES(:id,:key,:kind,:title,:url,:url,:now)"""),
            {'id':cid,'key':'url:'+hashed,'kind':kind,'title':record['title'],'url':canonical,'now':now})
    conn.execute(text("""INSERT INTO catalog_origins(id,catalog_item_id,source_kind,source_key,detail_uri,original_url,last_seen_at)
        VALUES(:id,:cid,'resources',:rid,:detail,:url,:now)
        ON CONFLICT(source_kind,source_key) DO NOTHING"""),
        {'id':stable_id(rid+':catalog-resource'),'cid':cid,'rid':rid,'detail':f'/resources/{rid}/','url':canonical,'now':now})
    conn.execute(text("UPDATE catalog_items SET is_deleted=0,availability='available' WHERE id=:id AND is_deleted=1"), {'id':cid})
    return cid, rid


def _refresh_titles_tags(conn, bindings, records, now, *, scoped=False):
    by_guid = {r['guid']:r for r in records}
    grouped = defaultdict(list)
    for b in bindings:
        grouped[(b['catalog_item_id'],b['resource_id'])].append(by_guid[b['guid']])
    search_index = CatalogSearchIndex(conn)
    resource_search = ResourceSearchIndex(conn)
    for (cid,rid), nodes in grouped.items():
        raw_metadata = conn.execute(text("SELECT metadata_json FROM catalog_items WHERE id=:id"), {'id':cid}).scalar()
        primary_guid = json.loads(raw_metadata or '{}').get('chrome_primary_guid')
        primary = next((n for n in nodes if n['guid'] == primary_guid), nodes[0])
        independent = conn.execute(text("""SELECT 1 FROM catalog_origins WHERE catalog_item_id=:id AND stale=0
            AND source_kind NOT IN ('bookmarks','resources') LIMIT 1"""), {'id':cid}).scalar()
        if not independent:
            conn.execute(text("UPDATE catalog_items SET title=:title,indexed_at=:now WHERE id=:id AND title IS NOT :title"), {'title':primary['title'],'now':now,'id':cid})
            updated = conn.execute(text("UPDATE resources SET title=:title WHERE id=:id AND title IS NOT :title"), {'title':primary['title'],'id':rid})
            if not scoped or updated.rowcount:
                resource_search.update_title(rid, primary['title'])
        # Folder tags reflect all active placements, including other sources.
        folders = [r['folder_path'] for r in _rows(conn, "SELECT folder_path FROM bookmark_bindings WHERE catalog_item_id=:id", {'id':cid})]
        catalog_folder_tags = set()
        for label in sorted({p.strip() for folder in folders for p in folder.split(' / ') if p.strip()}):
            from src.flowinone.catalog.query import _normalize_tag
            normalized = _normalize_tag(label)
            tid = stable_id('catalog-folder:'+normalized)
            conn.execute(text("INSERT INTO catalog_tags(id,name,normalized_name,created_at) VALUES(:id,:name,:norm,:now) ON CONFLICT(normalized_name) DO NOTHING"),
                         {'id':tid,'name':label[:160],'norm':normalized,'now':now})
            tid = conn.execute(text("SELECT id FROM catalog_tags WHERE normalized_name=:name"), {'name':normalized}).scalar()
            catalog_folder_tags.add(tid)
            conn.execute(text("INSERT OR IGNORE INTO catalog_item_tags(catalog_item_id,tag_id,source,created_at) VALUES(:cid,:tid,'folder',:now)"), {'cid':cid,'tid':tid,'now':now})
        conn.execute(text("""
            DELETE FROM catalog_item_tags WHERE catalog_item_id=:id AND source='folder'
            AND tag_id NOT IN (SELECT value FROM json_each(:tag_ids))
        """), {'id': cid, 'tag_ids': json.dumps(sorted(catalog_folder_tags))})
        resource_folder_tags = set()
        for leaf in sorted({folder.split(' / ')[-1].strip() for folder in folders if folder.strip()}):
            normalized = normalize_tag(leaf)
            if not normalized:
                continue
            tid = stable_id('resource-folder:'+normalized)
            conn.execute(text("INSERT INTO tags(id,name,normalized_name,created_at) VALUES(:id,:name,:norm,:now) ON CONFLICT(normalized_name) DO NOTHING"),
                         {'id':tid,'name':leaf[:120],'norm':normalized,'now':now})
            tid = conn.execute(text("SELECT id FROM tags WHERE normalized_name=:name"), {'name':normalized}).scalar()
            resource_folder_tags.add(tid)
            conn.execute(text("INSERT OR IGNORE INTO resource_tags(resource_id,tag_id,source,created_at) VALUES(:rid,:tid,'chrome_folder',:now)"), {'rid':rid,'tid':tid,'now':now})
        conn.execute(text("""
            DELETE FROM resource_tags WHERE resource_id=:id AND source='chrome_folder'
            AND tag_id NOT IN (SELECT value FROM json_each(:tag_ids))
        """), {'id': rid, 'tag_ids': json.dumps(sorted(resource_folder_tags))})
        item = conn.execute(text("SELECT title,description FROM catalog_items WHERE id=:id"), {'id':cid}).mappings().one()
        names = conn.execute(text("SELECT t.name FROM catalog_item_tags it JOIN catalog_tags t ON t.id=it.tag_id WHERE it.catalog_item_id=:id"), {'id':cid}).scalars().all()
        old_fts = search_index.get(cid)
        search_index.replace(cid, previous=old_fts, title=item['title'], description=item['description'],
                             tags=' '.join(names), extracted_text=(old_fts or {}).get('extracted_text'))


_NODE_FIELDS = (
    *SNAPSHOT_FIELDS, 'catalog_item_id', 'resource_id', 'unsupported_reason',
    'snapshot_fingerprint',
)


def _snapshot_nodes(conn, source_id, rowids=None):
    columns = ", ".join(("guid", *_NODE_FIELDS))
    if rowids is not None:
        if not rowids:
            return {}
        return {row['guid']: row for row in _rows(conn, f"""
            SELECT {columns} FROM chrome_bookmark_nodes
            WHERE rowid IN (SELECT value FROM json_each(:rowids))
        """, {'rowids': json.dumps(rowids)})}
    return {row['guid']: row for row in _rows(
        conn, f"SELECT {columns} FROM chrome_bookmark_nodes WHERE source_id=:id", {'id': source_id},
    )}


def _snapshot_fingerprints(conn, source_id):
    return {row['guid']: row for row in _rows(conn, """
        SELECT rowid,guid,snapshot_fingerprint,catalog_item_id,resource_id,unsupported_reason
        FROM chrome_bookmark_nodes WHERE source_id=:id
    """, {'id': source_id})}


def _update_nodes(conn, source_id, records, bindings, now, existing):
    by_guid = {binding['guid']: binding for binding in bindings}
    writes = []
    removed = set(existing)
    for record in records:
        guid = record['guid']
        binding = by_guid.get(guid)
        source_fields = record_snapshot_fields(record)
        node = dict(zip(SNAPSHOT_FIELDS, source_fields), source_id=source_id, guid=guid,
                    snapshot_fingerprint=snapshot_fingerprint(source_fields),
                    catalog_item_id=binding['catalog_item_id'] if binding else None,
                    resource_id=binding['resource_id'] if binding else None,
                    unsupported_reason=None if binding else 'not_public_http_scheme',
                    observed_at=now)
        previous = existing.get(guid)
        if previous is not None and previous['chrome_id'] == node['chrome_id']:
            removed.discard(guid)
            if all(previous[field] == node[field] for field in _NODE_FIELDS):
                continue
        writes.append(node)
    # Release obsolete numeric IDs before inserts, including when Chrome
    # reassigns an ID to another GUID in the same snapshot.
    if removed:
        conn.execute(text("DELETE FROM chrome_bookmark_nodes WHERE source_id=:id AND guid=:guid"),
                     [{'id': source_id, 'guid': guid} for guid in sorted(removed)])
    if writes:
        assignments = ", ".join(f"{field}=excluded.{field}" for field in (*_NODE_FIELDS, 'observed_at'))
        conn.execute(text(f"""
            INSERT INTO chrome_bookmark_nodes (
                source_id,guid,chrome_id,date_added,url,title,folder_path,folder_guids_json,
                catalog_item_id,resource_id,unsupported_reason,observed_at,snapshot_fingerprint
            ) VALUES (
                :source_id,:guid,:chrome_id,:date_added,:url,:title,:folder_path,:folder_guids_json,
                :catalog_item_id,:resource_id,:unsupported_reason,:observed_at,:snapshot_fingerprint
            )
            ON CONFLICT(source_id,guid) DO UPDATE SET {assignments}
        """), writes)
    return bool(removed or writes)


def _binding_projection(conn, source_id, guids=None):
    clause = "" if guids is None else "AND b.guid IN (SELECT value FROM json_each(:guids))"
    return conn.execute(text(f"""
        SELECT b.id, b.catalog_item_id, b.resource_id, b.canonical_url, b.status,
               b.conflict_reason, o.source_path, o.detail_uri, o.original_url, o.metadata_json, o.stale
        FROM bookmark_bindings b
        LEFT JOIN catalog_origins o ON o.source_kind='bookmarks'
                                  AND o.source_key='chrome-bookmark:' || b.id
        WHERE b.source_id=:id {clause} ORDER BY b.id
    """), {'id': source_id, 'guids': json.dumps(sorted(guids or ()))}).all()


def _affected_guids(conn, source_id, records, existing):
    # A validated JSON snapshot is authoritative for deletions. Older or
    # incomplete projections still go through the full reconciliation.
    known = conn.execute(text("""
        SELECT guid, status FROM bookmark_bindings WHERE source_id=:id
    """), {'id': source_id}).all()
    linked = {guid for guid, row in existing.items() if row['catalog_item_id'] and row['resource_id']}
    if linked != {row.guid for row in known} or any(
        row['unsupported_reason'] is None and guid not in linked for guid, row in existing.items()
    ):
        return None
    changed = set(existing)
    for record in records:
        guid = record['guid']
        old = existing.get(guid)
        if old and old['snapshot_fingerprint'] == snapshot_fingerprint(record_snapshot_fields(record)):
            changed.discard(guid)
        else:
            changed.add(guid)
    return changed | {row.guid for row in known if row.status != 'matched'}


def _scoped_bindings(conn, source_id, guids):
    bindings = {}
    params = {'source': source_id, 'guids': json.dumps(sorted(guids))}
    for row in _rows(conn, """
        SELECT b.rowid AS binding_rowid, b.*
        FROM json_each(:guids) AS affected
        CROSS JOIN bookmark_bindings b ON b.source_id=:source AND b.guid=affected.value
    """, params):
        bindings[row['id']] = row
    item_ids, resource_ids = set(), set()
    while bindings:
        items = {row['catalog_item_id'] for row in bindings.values()} - item_ids
        resources = {row['resource_id'] for row in bindings.values()} - resource_ids
        if not (items or resources):
            break
        item_ids.update(items)
        resource_ids.update(resources)
        rows = _rows(conn, """
            SELECT rowid AS binding_rowid, * FROM bookmark_bindings INDEXED BY idx_bookmark_binding_catalog
            WHERE source_id=:source AND catalog_item_id IN
                (SELECT value FROM json_each(:items))
            UNION
            SELECT rowid AS binding_rowid, * FROM bookmark_bindings INDEXED BY idx_bookmark_binding_resource
            WHERE source_id=:source AND resource_id IN
                (SELECT value FROM json_each(:resources))
        """, {'source': source_id, 'items': json.dumps(sorted(items)), 'resources': json.dumps(sorted(resources))})
        bindings.update((row['id'], row) for row in rows)
    # Preserve primary-bookmark selection when more than one node owns an item.
    return sorted(bindings.values(), key=lambda row: row['binding_rowid'])


def _reused_snapshot(conn, source, record_count):
    nodes, supported, linked = conn.execute(text("""
        SELECT COUNT(*), COUNT(*) FILTER (WHERE unsupported_reason IS NULL),
               COUNT(*) FILTER (WHERE unsupported_reason IS NULL
                                 AND catalog_item_id IS NOT NULL AND resource_id IS NOT NULL)
        FROM chrome_bookmark_nodes WHERE source_id=:id
    """), source).one()
    matched, unresolved = conn.execute(text("""
        SELECT COUNT(*), COUNT(*) FILTER (WHERE status!='matched')
        FROM bookmark_bindings WHERE source_id=:id
    """), source).one()
    # Retry unresolved bindings even when Chrome's JSON is unchanged. A
    # conflicting owner or a running enrichment job may have gone away.
    if nodes == record_count and supported == linked == matched and not unresolved:
        return dict(handled=set(range(record_count)), matched=matched, conflicts=0,
                    nodes=nodes, new_bindings=0, deleted_bindings=0, deleted_catalog=0,
                    deleted_resources=0, data_changed=False, snapshot_reused=True)
    return None


def validate_mirror_identities(records):
    for record in records:
        guid = record.get('guid') or ''
        try:
            valid = str(uuid.UUID(guid)) == guid.lower()
        except (ValueError, AttributeError):
            valid = False
        if not valid or not record.get('chrome_id'):
            raise ValueError('Chrome mirror needs valid GUID/id identities')
    if len({r['guid'] for r in records}) != len(records) or len({r['chrome_id'] for r in records}) != len(records):
        raise ValueError('Duplicate Chrome GUID/id; no deletions applied')


def reconcile_mirror(conn, records, source):
    from .backfill import bookmark_file_sha, read_bookmarks
    bookmark_path = Path(source['bookmark_path'])
    file_mtime = bookmark_path.stat().st_mtime
    complete, sha = read_bookmarks(bookmark_path)
    def signature(items):
        return Counter((r.get('guid'), r.get('chrome_id'), r['url'], r['title'], r['folder_path'],
                        str(r.get('date_added') or ''), tuple(r.get('folder_guids') or ())) for r in items)
    if records is not None and signature(complete) != signature(records):
        raise ValueError('Chrome mirror needs the unchanged, complete source snapshot')
    if records is None:
        # Catalog captures newly mirrored URLs at sync time, unlike an explicit import.
        for record in complete:
            record.pop('captured_at', None)
        records = complete
    validate_mirror_identities(records)
    if (sha == source.get('last_snapshot_sha256') and source.get('last_synced_at')
            and not conn.info.get('force_chrome_mirror')):
        reused = _reused_snapshot(conn, source, len(records))
        if reused is not None:
            reused['snapshot_mtime'] = file_mtime
            return reused
    now = utc_now_text()
    source_id = source['id']
    adopting = not source.get('last_synced_at')
    fingerprints = {} if adopting or conn.info.get('force_chrome_mirror') else _snapshot_fingerprints(conn, source_id)
    affected = None if adopting or conn.info.get('force_chrome_mirror') else _affected_guids(
        conn, source_id, records, fingerprints,
    )
    scoped = affected is not None
    by_guid = {r['guid']: r for r in records}
    if scoped:
        previous = _scoped_bindings(conn, source_id, affected)
        affected.update(b['guid'] for b in previous)
        existing = _snapshot_nodes(conn, source_id, [
            fingerprints[guid]['rowid'] for guid in affected if guid in fingerprints
        ])
    else:
        existing = _snapshot_nodes(conn, source_id)
        previous = _rows(conn, "SELECT * FROM bookmark_bindings WHERE source_id=:id ORDER BY rowid", source)
    before_projection = _binding_projection(conn, source_id, affected)
    candidate_c, candidate_r = set(), set()
    legacy = _rows(conn, "SELECT * FROM catalog_origins WHERE source_kind='bookmarks' AND source_key NOT LIKE 'chrome-bookmark:%'") if adopting else []
    candidate_c.update(o['catalog_item_id'] for o in legacy)
    for o in legacy:
        candidate_r.update(conn.execute(text("SELECT source_key FROM catalog_origins WHERE catalog_item_id=:id AND source_kind='resources'"), {'id':o['catalog_item_id']}).scalars())
        conn.execute(text("DELETE FROM catalog_origins WHERE id=:id"), o)
    # Legacy chrome_json placements were superseded by GUID origins. Manual,
    # Netscape and all other independent import sources remain intact.
    if adopting:
        candidate_r.update(b['resource_id'] for b in previous)
        for rid in candidate_r:
            conn.execute(text("DELETE FROM resource_origins WHERE resource_id=:id AND source='chrome_json' AND COALESCE(source_key,'') NOT LIKE 'chrome-bookmark:%'"), {'id':rid})
    removed = []
    for b in previous:
        r = by_guid.get(b['guid'])
        if r is None or _canonical(r['url']) is None:
            candidate_c.add(b['catalog_item_id'])
            candidate_r.add(b['resource_id'])
            _drop_binding(conn,b)
            removed.append(b['guid'])
    removed_guids = set(removed)
    bound = {b['guid'] for b in previous} - removed_guids
    created = 0
    selected = [r for r in records if not scoped or r['guid'] in affected]
    for r in selected:
        canonical = _canonical(r['url'])
        if canonical is None or r['guid'] in bound:
            continue
        cid, rid = _create_pair(conn,r,canonical,now)
        b = dict(id=stable_id(source['id']+':guid:'+r['guid']),source_id=source['id'],guid=r['guid'],chrome_id=r['chrome_id'],
                 date_added=str(r.get('date_added') or ''),catalog_item_id=cid,resource_id=rid,applied_url=r['url'],canonical_url=canonical,
                 observed_url=r['url'],folder_path=r['folder_path'],title=r['title'],last_seen_at=now)
        conn.execute(text("""INSERT INTO bookmark_bindings(id,source_id,guid,chrome_id,date_added,catalog_item_id,resource_id,
            applied_url,canonical_url,observed_url,folder_path,title,status,last_seen_at)
            VALUES(:id,:source_id,:guid,:chrome_id,:date_added,:catalog_item_id,:resource_id,:applied_url,:canonical_url,
            :observed_url,:folder_path,:title,'matched',:last_seen_at)"""), b)
        write_origins(conn,b,now=now)
        created += 1
    deleted_c, deleted_r = _remove_unreferenced(conn,candidate_c,candidate_r)
    scoped_bindings = _scoped_bindings(conn, source_id, affected) if scoped else None
    if scoped:
        shared = {b['guid'] for b in scoped_bindings} - affected
        existing.update(_snapshot_nodes(conn, source_id, [
            fingerprints[guid]['rowid'] for guid in shared if guid in fingerprints
        ]))
        affected.update(shared)
        selected = [r for r in records if r['guid'] in affected]
    reconciled = reconcile_bound_bookmarks(conn, selected, source['bookmark_path'], _mirror_dispatch=False,
                                          _bindings=scoped_bindings, _all_records=records)
    bindings = (_scoped_bindings(conn, source_id, affected) if scoped else
                _rows(conn,"SELECT * FROM bookmark_bindings WHERE source_id=:id ORDER BY rowid",source))
    for b in bindings:
        record = by_guid[b['guid']]
        # A held URL collision must not freeze its current Chrome placement or
        # per-source title. Only the accepted content URL remains on hold.
        if (b['folder_path'], b['title']) != (record['folder_path'], record['title']):
            b.update(folder_path=record['folder_path'], title=record['title'])
            conn.execute(text("UPDATE bookmark_bindings SET folder_path=:folder_path,title=:title WHERE id=:id"), b)
            write_origins(conn, b, now=now)
    native = conn.connection.driver_connection
    before_tags = native.total_changes
    _refresh_titles_tags(conn, bindings, selected, now, scoped=scoped)
    tags_changed = native.total_changes != before_tags
    nodes_changed = _update_nodes(conn, source_id, selected, bindings, now, existing)
    by_guid_binding = {b['guid']:b for b in bindings}
    for r in selected:
        b = by_guid_binding.get(r['guid'])
        if b:
            conn.execute(text("""
                UPDATE catalog_origins SET detail_uri=:url, original_url=:url
                WHERE source_kind='bookmarks' AND source_key=:key
                  AND (detail_uri IS NOT :url OR original_url IS NOT :url)
            """), {'url': r['url'], 'key': origin_key(b['id'])})
    if bookmark_file_sha(bookmark_path) != sha:
        raise ValueError('Chrome snapshot changed during synchronization; retry the complete source')
    data_changed = bool(adopting or deleted_c or deleted_r or tags_changed or nodes_changed
                        or before_projection != _binding_projection(conn, source_id, affected))
    if data_changed or sha != source.get('last_snapshot_sha256'):
        conn.execute(text("UPDATE bookmark_sources SET last_snapshot_sha256=:sha,last_synced_at=:now WHERE id=:id"),
                     {'id':source['id'],'sha':sha,'now':datetime.now(timezone.utc).isoformat()})
    if scoped:
        matched, conflicts = conn.execute(text("""
            SELECT COUNT(*) FILTER (WHERE status='matched'), COUNT(*) FILTER (WHERE status='conflict')
            FROM bookmark_bindings WHERE source_id=:id
        """), source).one()
        reconciled.update(matched=matched, conflicts=conflicts)
        cache_delta = {
            'previous': [[source_id, source['last_snapshot_sha256'], source['last_synced_at']]],
            'items': sorted(candidate_c | {b['catalog_item_id'] for b in bindings}),
            'resources': sorted(candidate_r | {b['resource_id'] for b in bindings}),
            'deleted_resource_ids': deleted_r,
            'retired_urls': sorted({row['url'] for guid, row in existing.items()
                                    if row['unsupported_reason'] is None
                                    and (guid not in by_guid or row['url'] != by_guid[guid]['url'])}),
        }
        reconciled['_cache_delta'] = cache_delta
    return {**reconciled,'handled':set(range(len(records))),'nodes':len(records),'new_bindings':created,
            'deleted_bindings':len(removed),'deleted_catalog':len(deleted_c),'deleted_resources':len(deleted_r),
            'data_changed':data_changed}


def _retained_thumbnails(conn, candidates):
    origin_ref = "CASE WHEN json_valid(metadata_json) THEN json_extract(metadata_json, '$.thumbnail_ref') END"
    route_pattern = "'/api/bookmark-thumbnails/*/image'"
    ids_by_route = {f'/api/bookmark-thumbnails/{media_id}/image': media_id for media_id in candidates}
    routes = conn.execute(text(f"""
        SELECT thumbnail_ref FROM catalog_items
        WHERE thumbnail_ref GLOB {route_pattern} AND thumbnail_ref IN (SELECT value FROM json_each(:routes))
        UNION
        SELECT ({origin_ref}) FROM catalog_origins
        WHERE stale=0 AND ({origin_ref}) GLOB {route_pattern}
          AND ({origin_ref}) IN (SELECT value FROM json_each(:routes))
    """), {'routes': json.dumps(list(ids_by_route))}).scalars()
    retained = {ids_by_route[route] for route in routes}
    retained.update(conn.execute(text("""
        SELECT thumbnail_media_id FROM resources
        WHERE thumbnail_media_id IN (SELECT value FROM json_each(:ids))
    """), {'ids': json.dumps(sorted(candidates))}).scalars())
    return retained


def _resource_asset_paths(conn):
    return conn.exec_driver_sql("""
        SELECT thumbnail_path FROM resources WHERE thumbnail_path IS NOT NULL
        UNION ALL SELECT favicon_path FROM resources WHERE favicon_path IS NOT NULL
        UNION ALL SELECT screenshot_path FROM resources WHERE screenshot_path IS NOT NULL
    """).scalars()


def maintain_mirror_cache(database, store=None, *, deleted_content=False, reuse_snapshot=False, delta=None):
    """Run after the library transaction commits; safe to repeat after a crash."""
    with database.engine.connect() as conn:
        if not mirror_enabled(conn):
            return {}
        snapshots = conn.exec_driver_sql("""
            SELECT id, last_snapshot_sha256, last_synced_at FROM bookmark_sources
            WHERE sync_mode='mirror' ORDER BY id
        """).all()
    if store is None:
        from src.file_handler.thumbnails.store import get_thumbnail_store
        store = get_thumbnail_store()
    # A restored or replaced thumbnail database needs its own completion record.
    cache_snapshot = json.dumps([tuple(row) for row in snapshots])
    previous_cache = store.get_state('chrome_mirror_snapshot') if reuse_snapshot or delta is not None else None
    if reuse_snapshot and previous_cache == cache_snapshot:
        return {}
    # If a previous cleanup was interrupted, replay performs a full repair.
    scoped = (delta is not None and [row.id for row in snapshots] == [delta['previous'][0][0]]
              and previous_cache == json.dumps(delta['previous']))
    with database.engine.connect() as conn:
        if scoped:
            params = {'items': json.dumps(delta['items']), 'resources': json.dumps(delta['resources']),
                      'source': snapshots[0].id}
            nodes = _rows(conn, """
                SELECT n.* FROM (
                    SELECT rowid FROM chrome_bookmark_nodes WHERE catalog_item_id IN (SELECT value FROM json_each(:items))
                    UNION
                    SELECT rowid FROM chrome_bookmark_nodes WHERE resource_id IN (SELECT value FROM json_each(:resources))
                ) AS affected
                CROSS JOIN chrome_bookmark_nodes n ON n.rowid=affected.rowid
                WHERE n.source_id=:source ORDER BY n.chrome_id
            """, params)
            old_by_catalog = dict(conn.execute(text("""
                SELECT id, thumbnail_ref FROM catalog_items WHERE id IN (SELECT value FROM json_each(:items))
            """), params).all())
        else:
            nodes = _rows(conn,"SELECT n.* FROM chrome_bookmark_nodes n JOIN bookmark_sources s ON s.id=n.source_id WHERE s.sync_mode='mirror'")
            old_by_catalog = dict(conn.execute(text("SELECT id,thumbnail_ref FROM catalog_items")).all())
    lookups = {}
    candidates = store.bookmark_media_ids(delta['retired_urls']) if scoped and delta['retired_urls'] else set()
    for n in nodes:
        if n['unsupported_reason']:
            continue
        lookup = store.register_bookmark(n['url'],n['title'],{'folder_path':n['folder_path']},only_if_new=True)
        previous_ref = old_by_catalog.get(n['catalog_item_id']) or ''
        match = re.fullmatch(r'/api/bookmark-thumbnails/([0-9a-f]{40})/image',previous_ref)
        if match:
            store.reuse_thumbnail(match[1],lookup.media_id)
        lookups[n['guid']] = lookup
    # Cache lookups use a different SQLite database. Never wait on that database
    # while holding the library writer, or a thumbnail operation can block UI writes.
    routes = {media_id: store.thumbnail_route(media_id) for media_id in {lookup.media_id for lookup in lookups.values()}}
    with database.write_transaction() as conn:
        native = conn.connection.driver_connection
        before = native.total_changes
        catalog_routes = {}
        resource_media = {}
        for n in nodes:
            lookup = lookups.get(n['guid'])
            if not lookup:
                continue
            route = routes[lookup.media_id]
            catalog_routes[n['catalog_item_id']] = route
            resource_media[n['resource_id']] = lookup.media_id
            key = origin_key(stable_id(n['source_id']+':guid:'+n['guid']))
            raw = conn.execute(text("SELECT metadata_json FROM catalog_origins WHERE source_kind='bookmarks' AND source_key=:key"), {'key':key}).scalar()
            if raw is not None:
                metadata = json.loads(raw or '{}')
                if metadata.get('thumbnail_ref') != route:
                    metadata['thumbnail_ref'] = route
                    conn.execute(text("UPDATE catalog_origins SET metadata_json=:meta WHERE source_kind='bookmarks' AND source_key=:key"), {'meta':json.dumps(metadata,ensure_ascii=False),'key':key})
        # Several bookmark URLs can share one item. Apply the final reference
        # once, while retaining each origin's own thumbnail above.
        if catalog_routes:
            conn.execute(text("UPDATE catalog_items SET thumbnail_ref=:route WHERE id=:id AND thumbnail_ref IS NOT :route"),
                         [{'id': item_id, 'route': route} for item_id, route in catalog_routes.items()])
            conn.execute(text("UPDATE resources SET thumbnail_media_id=:media WHERE id=:id AND thumbnail_media_id IS NOT :media"),
                         [{'id': resource_id, 'media': media_id} for resource_id, media_id in resource_media.items()])
        if native.total_changes != before:
            from src.flowinone.catalog.browse import CatalogService
            CatalogService.mark_browse_data_changed(database, connection=conn)
        if scoped:
            keep = _retained_thumbnails(conn, candidates) if candidates else set()
            refs = ()
        else:
            # A full repair must retain references from every Catalog source.
            keep = set(conn.execute(text("SELECT thumbnail_media_id FROM resources WHERE thumbnail_media_id IS NOT NULL")).scalars())
            refs = list(conn.execute(text("SELECT thumbnail_ref FROM catalog_items WHERE thumbnail_ref IS NOT NULL")).scalars())
            refs += [json.loads(o['metadata_json'] or '{}').get('thumbnail_ref','') for o in _rows(conn,"SELECT metadata_json FROM catalog_origins WHERE stale=0")]
        keep.update(l.media_id for l in lookups.values())
        prune = not scoped or bool(candidates - keep)
        if prune:
            keep_paths = set(filter(None, _resource_asset_paths(conn)))
    result = {}
    if prune:
        for ref in refs:
            m = re.fullmatch(r'/api/bookmark-thumbnails/([0-9a-f]{40})/image',ref or '')
            if m:
                keep.add(m[1])
        result = store.prune_bookmarks(keep, keep_paths=keep_paths,
                                       candidates=candidates if scoped else None)
    if not scoped or delta['deleted_resource_ids']:
        result.update(prune_resource_files(database, resource_ids=delta['deleted_resource_ids'] if scoped else None))
    if delta is None:
        result['storage_reclaim'] = reclaim_mirror_storage(database.path,Path(store.db_path),optimize=deleted_content)
    if not result.get('errors') and not any(state.get('deferred') or state.get('checkpoint_busy')
                                            for state in result.get('storage_reclaim', {}).values()):
        store.set_state('chrome_mirror_snapshot', cache_snapshot)
    return result


def configure_mirror_storage(database_path, cache_path):
    """One-time setup during explicit enable, with Web/Worker stopped."""
    for path in (database_path,cache_path):
        with sqlite3.connect(path) as conn:
            if conn.execute('PRAGMA auto_vacuum').fetchone()[0] != 2:
                conn.execute('PRAGMA auto_vacuum=INCREMENTAL')
                conn.execute('VACUUM')
                conn.execute('PRAGMA wal_checkpoint(TRUNCATE)')


def reclaim_mirror_storage(database_path, cache_path, *, optimize=False):
    result = {}
    for path in (database_path,cache_path):
        try:
            with sqlite3.connect(path,timeout=1) as conn:
                if optimize and path==database_path:
                    for table in ('catalog_fts','resource_fts'):
                        conn.execute(f"INSERT INTO {table}({table}) VALUES('optimize')")
                    conn.commit()
                enabled = conn.execute('PRAGMA auto_vacuum').fetchone()[0] == 2
                if enabled:
                    free = conn.execute('PRAGMA freelist_count').fetchone()[0]
                    if free:
                        # sqlite3 on supported Python versions can step this
                        # pragma only once per execute. Drain it in one writer
                        # transaction rather than fsync once for every page.
                        conn.execute('BEGIN IMMEDIATE')
                        while free:
                            conn.execute('PRAGMA incremental_vacuum')
                            remaining = conn.execute('PRAGMA freelist_count').fetchone()[0]
                            if remaining >= free:
                                break
                            free = remaining
                        conn.commit()
                checkpoint = conn.execute('PRAGMA wal_checkpoint(TRUNCATE)').fetchone()
                result[Path(path).name] = {'incremental_vacuum':enabled,'checkpoint_busy':bool(checkpoint[0])}
        except sqlite3.OperationalError as exc:
            if 'locked' not in str(exc).lower() and 'busy' not in str(exc).lower():
                raise
            result[Path(path).name] = {'deferred':True}
    return result


def _managed_resource_files(content, assets, resource_ids):
    if resource_ids is None:
        for root in (content, assets):
            for path in root.rglob('*'):
                yield root, path
        return
    # Resource writers use content/<category>/<id>/ and assets/thumbnails/<id>.<ext>.
    # The full maintenance path also finds orphaned files outside these layouts.
    if content.is_dir():
        for category in content.iterdir():
            if not category.is_dir() or category.is_symlink():
                continue
            for resource_id in resource_ids:
                folder = category / resource_id
                if folder.is_dir() and not folder.is_symlink():
                    for path in folder.iterdir():
                        yield content, path
    if assets.is_dir():
        for path in assets.iterdir():
            if path.stem in resource_ids:
                yield assets, path


def prune_resource_files(database, *, resource_ids=None):
    """Reclaim managed files for deleted resources; never follow external paths."""
    from src.flowinone.resource_library.settings import get_resource_settings
    settings = get_resource_settings()
    configured = database.path == settings.database_path
    content = (settings.content_dir if configured else database.path.parent/'content').resolve()
    assets = ((settings.data_dir if configured else database.path.parent)/'assets'/'thumbnails').resolve()
    if resource_ids is not None:
        resource_ids = {rid for rid in resource_ids if re.fullmatch(r'[0-9a-f]{32}', rid)}
        if not resource_ids:
            return {'deleted_resource_files': 0, 'freed_resource_file_bytes': 0}
    candidates = {}
    for root, path in _managed_resource_files(content, assets, resource_ids):
        owner = path.stem if root == assets else path.parent.name
        if re.fullmatch(r'[0-9a-f]{32}', owner) and path.is_file():
            resolved = path.resolve()
            if root in resolved.parents:
                candidates[path] = (owner, resolved)
    if not candidates:
        return {'deleted_resource_files': 0, 'freed_resource_file_bytes': 0}
    with database.engine.connect() as conn:
        alive = set(conn.execute(text("""
            SELECT id FROM resources WHERE id IN (SELECT value FROM json_each(:ids))
        """), {'ids': json.dumps(sorted({owner for owner, _ in candidates.values()}))}).scalars())
        referenced = {str(Path(p).resolve()) for p in conn.execute(text('SELECT content_path FROM resource_contents')).scalars() if p}
        referenced.update(str(Path(p).resolve()) for p in _resource_asset_paths(conn) if p)
    removed, freed = 0, 0
    for path, (owner, resolved) in candidates.items():
        if owner in alive or str(resolved) in referenced or not path.is_file() or path.resolve() != resolved:
            continue
        try:
            size = path.stat().st_size
            path.unlink()
        except FileNotFoundError:
            continue
        removed += 1
        freed += size
    return {'deleted_resource_files':removed,'freed_resource_file_bytes':freed}
