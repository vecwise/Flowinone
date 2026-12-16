"""Identity/backfill contracts use temporary databases and bookmark files only."""

from __future__ import annotations

import copy
import json
import sqlite3
import uuid
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import text

from scripts.bookmark_bindings import preview
from src.file_handler import chrome_bookmarks
from src.flowinone.bookmarks.backfill import apply_plan, build_plan, read_bookmarks
from src.flowinone.bookmarks.identity import reconcile_bound_bookmarks
from src.flowinone.bookmarks.snapshot import read_snapshot
from src.flowinone.catalog.browse import CatalogService
from src.flowinone.catalog.sync import CatalogSyncService
from src.flowinone.resource_library.database import ResourceDatabase
from src.flowinone.resource_library.importers import load_bookmarks
from src.flowinone.resource_library.service import ResourceService


@pytest.fixture
def seeded(tmp_path, monkeypatch):
    def seed(urls=("https://example.com/old",), selected=None):
        path = tmp_path / "Default" / "AccountBookmarks"
        path.parent.mkdir(exist_ok=True)
        folder_guid = str(uuid.uuid4())
        nodes = [{"type": "url", "id": str(i + 10), "guid": str(uuid.uuid4()),
                  "date_added": "13300000000000000", "name": f"Bookmark {i}", "url": url}
                 for i, url in enumerate(urls)]
        payload = {"roots": {"bookmark_bar": {"type": "folder", "name": "Bookmarks Bar", "guid": str(uuid.uuid4()),
                    "children": [{"type": "folder", "name": "hin", "guid": folder_guid, "children": nodes}]}}}
        path.write_text(json.dumps(payload))
        monkeypatch.setattr(chrome_bookmarks, "CHROME_BOOKMARK_PATH", str(path))
        monkeypatch.setattr("src.flowinone.catalog.sync.lookup_thumbnail_for_bookmark",
                            lambda *a, **kw: SimpleNamespace(route="/thumbnail/old", sub_type="metadata"))
        db = ResourceDatabase(tmp_path / "library.db")
        service = ResourceService(db, link_thumbnail_cache=False)
        service.import_records(load_bookmarks(path), enqueue=False)
        sync = CatalogSyncService(db)
        assert sync.sync(("resources", "bookmarks"))["bookmarks"]["status"] == "complete"
        baseline = {"snapshot": {"bookmark_path": str(path)},
                    "hin_folders": [{"guid": folder_guid, "path": "Bookmarks Bar / hin"}], "bookmarks": []}
        with db.engine.connect() as conn:
            for index, node in enumerate(nodes):
                identity, canonical = sync._url_identity(node["url"])
                cid = conn.execute(text("SELECT id FROM catalog_items WHERE identity_key=:key"), {"key": identity}).scalar_one()
                rid = conn.execute(text("SELECT id FROM resources WHERE canonical_url=:url"), {"url": canonical}).scalar_one()
                baseline["bookmarks"].append({"classification": "matched" if selected is None or index in selected else "unmatched",
                    "guid": node["guid"], "title": node["name"], "canonical": canonical, "catalog_id": cid, "resource_id": rid})
        first = baseline["bookmarks"][0]
        CatalogService(db).record_event(first["catalog_id"], "favorite")
        service.replace_tags(first["resource_id"], ["Keep my tag"])
        return SimpleNamespace(db=db, path=path, nodes=nodes, payload=payload, baseline=baseline,
                               service=service, sync=sync, cid=first["catalog_id"], rid=first["resource_id"])
    return seed


def protected(seed):
    with seed.db.engine.connect() as conn:
        return {table: [tuple(row) for row in conn.execute(text(f"SELECT * FROM {table} ORDER BY 1,2"))]
                for table in ("item_user_state", "catalog_item_tags", "resource_tags")}


def plan_for(seed):
    with seed.db.engine.connect() as conn:
        return build_plan(conn, seed.path, seed.baseline)


def apply(seed, plan=None):
    with seed.db.write_transaction() as conn:
        return apply_plan(conn, plan or plan_for(seed), seed.path, seed.baseline)


def observe(seed):
    records, _ = read_bookmarks(seed.path)
    with seed.db.write_transaction() as conn:
        return reconcile_bound_bookmarks(conn, records, str(seed.path))


def write_nodes(seed):
    seed.path.write_text(json.dumps(seed.payload))


def test_preview_backfill_preserve_rows_state_tags_and_are_idempotent(seeded):
    seed = seeded(("https://example.com/old", "https://example.com/old"))
    before = protected(seed)
    with seed.db.engine.connect() as conn:
        old_items = list(conn.execute(text("SELECT id FROM catalog_items" )).scalars())
        old_resources = list(conn.execute(text("SELECT id FROM resources")).scalars())
    plan = plan_for(seed)
    assert plan["counts"]["new_bindings"] == 2
    assert plan["counts"]["shared_rows"] == 1
    assert protected(seed) == before
    apply(seed, plan)
    assert protected(seed) == before
    with seed.db.engine.connect() as conn:
        assert list(conn.execute(text("SELECT id FROM catalog_items")).scalars()) == old_items
        assert list(conn.execute(text("SELECT id FROM resources")).scalars()) == old_resources
        assert conn.execute(text("SELECT COUNT(*) FROM bookmark_bindings")).scalar() == 2
        assert conn.execute(text("SELECT COUNT(*) FROM catalog_origins WHERE source_key LIKE 'chrome-bookmark:%'")).scalar() == 2
    again = plan_for(seed)
    assert again["counts"]["new_bindings"] == 0
    assert again["counts"]["already_bound"] == 2
    apply(seed, again)
    assert protected(seed) == before


def test_url_change_keeps_ids_and_resource_projection_and_import_do_not_duplicate(seeded):
    seed = seeded()
    apply(seed)
    before = protected(seed)
    seed.nodes[0]["url"] = "https://new.example.com/moved"
    write_nodes(seed)
    assert seed.sync.sync(("bookmarks",))["bookmarks"]["status"] == "complete"
    assert seed.sync.sync(("resources",))["resources"]["status"] == "complete"
    seed.service.import_file(seed.path, enqueue=False)
    assert protected(seed) == before
    with seed.db.engine.connect() as conn:
        assert conn.execute(text("SELECT id FROM catalog_items")).scalars().all() == [seed.cid]
        resource = conn.execute(text("SELECT id,canonical_url,original_url FROM resources")).mappings().one()
        assert resource["id"] == seed.rid
        assert resource["canonical_url"] == seed.nodes[0]["url"]
        assert resource["original_url"] == "https://example.com/old"
        assert conn.execute(text("SELECT COUNT(*) FROM bookmark_url_history")).scalar() == 1
    observe(seed)
    with seed.db.engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM bookmark_url_history")).scalar() == 1


def test_single_resource_refresh_keeps_shared_bindings_and_other_items(seeded):
    seed = seeded(("https://example.org/shared", "https://example.org/shared", "https://example.org/other"))
    apply(seed)
    other = seed.baseline["bookmarks"][2]
    catalog = CatalogService(seed.db)
    before = catalog.get(other["catalog_id"])
    seed.service.update_resource(seed.rid, {"title": "Revised title"})
    assert catalog.get(seed.cid)["title"] == "Revised title"
    assert catalog.get(other["catalog_id"]) == before
    with seed.db.engine.connect() as conn:
        assert conn.exec_driver_sql(
            "SELECT count(*) FROM bookmark_bindings WHERE resource_id=? AND catalog_item_id=?",
            (seed.rid, seed.cid),
        ).scalar_one() == 2
    assert seed.sync.sync(("resources",))["resources"]["status"] == "complete"
    assert catalog.get(seed.cid)["title"] == "Revised title"


def test_shared_row_divergence_holds_then_converges_without_splitting(seeded):
    seed = seeded(("https://example.com/old", "https://example.com/old"))
    apply(seed)
    before = protected(seed)
    seed.nodes[0]["url"] = "https://example.com/new"
    write_nodes(seed)
    assert seed.sync.sync(("bookmarks",))["bookmarks"]["status"] == "complete"
    with seed.db.engine.connect() as conn:
        assert set(conn.execute(text("SELECT conflict_reason FROM bookmark_bindings")).scalars()) == {"shared_row_divergence"}
        assert conn.execute(text("SELECT canonical_url FROM resources")).scalar() == "https://example.com/old"
        assert conn.execute(text("SELECT COUNT(*) FROM catalog_origins WHERE source_key LIKE 'chrome-bookmark:%' AND stale=0")).scalar() == 2
    seed.nodes[1]["url"] = seed.nodes[0]["url"]
    write_nodes(seed)
    assert observe(seed)["matched"] == 2
    assert protected(seed) == before
    with seed.db.engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM catalog_items")).scalar() == 1
        assert conn.execute(text("SELECT COUNT(*) FROM resources")).scalar() == 1


def test_target_collision_does_not_merge_or_steal_favorite(seeded):
    seed = seeded(("https://example.com/old", "https://example.com/occupied"), selected={0})
    apply(seed)
    before = protected(seed)
    seed.nodes[0]["url"] = seed.nodes[1]["url"]
    write_nodes(seed)
    assert observe(seed)["conflicts"] == 1
    with seed.db.engine.connect() as conn:
        assert conn.execute(text("SELECT conflict_reason FROM bookmark_bindings")).scalar() == "target_url_already_owned"
        assert conn.execute(text("SELECT canonical_url FROM resources WHERE id=:id"), {"id": seed.rid}).scalar() == "https://example.com/old"
        assert conn.execute(text("SELECT COUNT(*) FROM resources")).scalar() == 2
    assert protected(seed) == before


def test_excluded_nodes_not_imported_and_renames_keep_binding(seeded):
    seed = seeded()
    apply(seed)
    before = protected(seed)
    seed.payload["roots"]["bookmark_bar"]["children"][0]["name"] = "renamed hin"
    seed.nodes.append({**seed.nodes[0], "guid": str(uuid.uuid4()), "id": "100", "url": "https://example.com/excluded"})
    write_nodes(seed)
    seed.service.import_file(seed.path, enqueue=False)
    seed.sync.sync(("bookmarks",))
    with seed.db.engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM resources")).scalar() == 1
        assert conn.execute(text("SELECT COUNT(*) FROM catalog_items")).scalar() == 1
        assert conn.execute(text("SELECT folder_path FROM bookmark_bindings")).scalar() == "Bookmarks Bar / renamed hin"
        assert set(conn.execute(text("""
            SELECT t.name FROM catalog_tags t JOIN catalog_item_tags it ON it.tag_id=t.id WHERE it.source='folder'
        """)).scalars()) == {'folder:Bookmarks Bar', 'folder:renamed hin'}
    after = protected(seed)
    assert after['item_user_state'] == before['item_user_state']
    assert after['resource_tags'] == before['resource_tags']
    assert [r for r in after['catalog_item_tags'] if r[2] != 'folder'] == [
        r for r in before['catalog_item_tags'] if r[2] != 'folder'
    ]


def test_stale_or_edited_preview_rolls_back_every_binding(seeded):
    seed = seeded()
    plan = plan_for(seed)
    tampered = copy.deepcopy(plan)
    tampered["bindings"][0]["id"] = "different-id"
    with pytest.raises(ValueError, match="edited"):
        apply(seed, tampered)
    CatalogService(seed.db).record_event(seed.cid, "unfavorite")
    with pytest.raises(ValueError, match="stale"):
        apply(seed, plan)
    with seed.db.engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM bookmark_sources")).scalar() == 0
        assert conn.execute(text("SELECT COUNT(*) FROM bookmark_bindings")).scalar() == 0


def test_numeric_fallback_can_gain_guid_but_reused_id_is_held(seeded):
    seed = seeded()
    apply(seed)
    with seed.db.write_transaction() as conn:
        conn.execute(text("UPDATE bookmark_bindings SET guid=NULL"))
    assert observe(seed)["matched"] == 1
    with seed.db.engine.connect() as conn:
        assert conn.execute(text("SELECT guid FROM bookmark_bindings")).scalar() == seed.nodes[0]["guid"]
    seed.nodes[0]["guid"] = str(uuid.uuid4())
    write_nodes(seed)
    assert observe(seed)["conflicts"] == 1
    with seed.db.engine.connect() as conn:
        assert conn.execute(text("SELECT conflict_reason FROM bookmark_bindings")).scalar() == "guid_id_disagreement"


def test_running_resource_job_holds_url_change(seeded):
    seed = seeded()
    apply(seed)
    from src.flowinone.resource_library.jobs import JobQueue
    JobQueue(seed.db).queue("fetch_metadata", resource_id=seed.rid, payload={"url": "https://example.com/old"})
    with seed.db.write_transaction() as conn:
        conn.execute(text("UPDATE processing_jobs SET status='running'"))
    seed.nodes[0]["url"] = "https://example.com/new"
    write_nodes(seed)
    assert observe(seed)["conflicts"] == 1
    with seed.db.engine.connect() as conn:
        assert conn.execute(text("SELECT conflict_reason FROM bookmark_bindings")).scalar() == "resource_job_running"


def test_bound_metadata_cannot_change_resource_url(seeded, monkeypatch, tmp_path):
    seed = seeded()
    apply(seed)
    from src.flowinone.resource_library.enrichment import EnrichmentService
    from src.flowinone.resource_library.extractors import ExtractedMetadata
    from src.flowinone.resource_library.settings import ResourceSettings
    fake = SimpleNamespace(fetch_metadata=lambda url: ExtractedMetadata(title="Refreshed", canonical_url="https://example.com/unapproved"))
    monkeypatch.setattr("src.flowinone.resource_library.enrichment.extractor_for", lambda *a, **k: fake)
    settings = replace(ResourceSettings.from_environment(), data_dir=tmp_path / "data",
                       database_path=seed.db.path, content_dir=tmp_path / "content")
    EnrichmentService(seed.db, settings=settings).fetch_metadata(seed.rid)
    with seed.db.engine.connect() as conn:
        assert conn.execute(text("SELECT canonical_url FROM resources")).scalar() == "https://example.com/old"
        assert conn.execute(text("SELECT COUNT(*) FROM catalog_items")).scalar() == 1


def test_snapshot_includes_committed_wal_and_does_not_touch_source(tmp_path):
    path = tmp_path / "wal.db"
    writer = sqlite3.connect(path)
    writer.execute("PRAGMA journal_mode=WAL")
    writer.execute("CREATE TABLE data(value TEXT)")
    writer.execute("INSERT INTO data VALUES ('committed')")
    writer.commit()
    files = [path, tmp_path / "wal.db-wal", tmp_path / "wal.db-shm"]
    before = {p: p.read_bytes() for p in files}
    memory, metadata = read_snapshot(path)
    assert memory.execute("SELECT * FROM data").fetchall() == [("committed",)]
    assert metadata["committed_wal_frames"] > 0
    with pytest.raises(sqlite3.OperationalError, match="readonly"):
        memory.execute("INSERT INTO data VALUES ('blocked')")
    memory.close()
    assert {p: p.read_bytes() for p in files} == before
    writer.close()


def test_standalone_preview_does_not_migrate_database(seeded):
    seed = seeded()
    with seed.db.write_transaction() as conn:
        for table in ("bookmark_url_history", "bookmark_bindings", "bookmark_sources"):
            conn.execute(text(f"DROP TABLE {table}"))
        conn.execute(text("UPDATE alembic_version SET version_num='0012_catalog_duplicate_reviews'"))
    result = preview(seed.db.path, seed.path, seed.baseline, expected_count=1)
    assert result["counts"]["new_bindings"] == 1
    with seed.db.engine.connect() as conn:
        assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar() == "0012_catalog_duplicate_reviews"
        assert not conn.execute(text("SELECT 1 FROM sqlite_master WHERE name='bookmark_bindings'")).scalar()


def test_missing_bookmarks_keep_content_and_state(seeded):
    seed = seeded()
    apply(seed)
    before = protected(seed)
    seed.nodes.clear()
    write_nodes(seed)
    seed.sync.sync(("bookmarks",))
    assert protected(seed) == before
    with seed.db.engine.connect() as conn:
        assert conn.execute(text("SELECT status FROM bookmark_bindings")).scalar() == "missing"
        assert conn.execute(text("SELECT COUNT(*) FROM catalog_items")).scalar() == 1
        assert conn.execute(text("SELECT COUNT(*) FROM resources")).scalar() == 1


def test_source_switch_and_partial_snapshot_fail_closed(seeded, tmp_path):
    seed = seeded(("https://example.com/a", "https://example.com/b"))
    apply(seed)
    records = load_bookmarks(seed.path)
    with pytest.raises(ValueError, match="complete source"):
        seed.service.import_records(records[:1], enqueue=False)
    records, _ = read_bookmarks(seed.path)
    other = tmp_path / "AnotherProfile" / "AccountBookmarks"
    with seed.db.write_transaction() as conn:
        with pytest.raises(ValueError, match="profile/storage changed"):
            reconcile_bound_bookmarks(conn, records, str(other))


def test_changed_bookmark_invalidates_preview_without_writes(seeded):
    seed = seeded()
    plan = plan_for(seed)
    seed.nodes[0]["url"] = "https://example.com/changed-before-approval"
    write_nodes(seed)
    with pytest.raises(ValueError, match="stale"):
        apply(seed, plan)
    with seed.db.engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM bookmark_bindings")).scalar() == 0


def test_invalid_apply_confirmation_never_upgrades_database(seeded, monkeypatch, tmp_path):
    seed = seeded()
    from scripts.bookmark_bindings import main
    baseline_file = tmp_path / "baseline.json"
    plan_file = tmp_path / "plan.json"
    baseline_file.write_text(json.dumps(seed.baseline))
    plan_file.write_text(json.dumps(preview(seed.db.path, seed.path, seed.baseline)))
    monkeypatch.setattr("sys.argv", ["bookmark_bindings.py", "apply", "--database", str(seed.db.path),
        "--bookmarks", str(seed.path), "--baseline", str(baseline_file), "--plan", str(plan_file),
        "--confirm-plan", "unapproved"])
    monkeypatch.setattr("src.flowinone.resource_library.database.backup_database",
                        lambda *a: pytest.fail("backup must not run before valid approval"))
    assert main() == 1


def test_explicit_cli_apply_creates_backup_and_only_approved_bindings(seeded, monkeypatch, tmp_path):
    seed = seeded()
    from scripts.bookmark_bindings import main
    baseline_file = tmp_path / "baseline.json"
    plan_file = tmp_path / "plan.json"
    baseline_file.write_text(json.dumps(seed.baseline))
    reviewed = preview(seed.db.path, seed.path, seed.baseline)
    plan_file.write_text(json.dumps(reviewed))
    before = protected(seed)
    monkeypatch.setattr("sys.argv", ["bookmark_bindings.py", "apply", "--database", str(seed.db.path),
        "--bookmarks", str(seed.path), "--baseline", str(baseline_file), "--plan", str(plan_file),
        "--confirm-plan", reviewed["approval_digest"]])
    assert main() == 0
    assert list((tmp_path / "backups").glob("*.bak"))
    assert protected(seed) == before
    with seed.db.engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM bookmark_bindings")).scalar() == 1


def test_external_resource_url_edit_is_reported_without_another_change(seeded):
    seed = seeded()
    apply(seed)
    with seed.db.write_transaction() as conn:
        conn.execute(text("UPDATE resources SET canonical_url='https://example.com/external'"))
    assert observe(seed)["conflicts"] == 1
    with seed.db.engine.connect() as conn:
        assert conn.execute(text("SELECT conflict_reason FROM bookmark_bindings")).scalar() == "stored_url_changed_outside_binding"
        assert conn.execute(text("SELECT COUNT(*) FROM resources")).scalar() == 1


def test_snapshot_ignores_uncommitted_wal_frames(tmp_path):
    path = tmp_path / "uncommitted.db"
    writer = sqlite3.connect(path)
    writer.execute("PRAGMA journal_mode=WAL")
    writer.execute("PRAGMA cache_size=1")
    writer.execute("CREATE TABLE data(value TEXT)")
    writer.execute("INSERT INTO data VALUES ('committed')")
    writer.commit()
    writer.executemany("INSERT INTO data VALUES (?)", [("pending" * 1000,) for _ in range(40)])
    memory, _ = read_snapshot(path)
    assert memory.execute("SELECT COUNT(*) FROM data").fetchone()[0] == 1
    assert memory.execute("SELECT value FROM data").fetchone()[0] == "committed"
    memory.close()
    writer.rollback()
    writer.close()


def enable_mirror(seed, monkeypatch, tmp_path):
    from src.file_handler.thumbnails.store import ThumbnailStore
    store = ThumbnailStore(str(tmp_path / 'mirror-cache.db'),str(tmp_path / 'mirror-thumbs'))
    monkeypatch.setattr('src.file_handler.thumbnails.store.get_thumbnail_store',lambda:store)
    apply(seed)
    with seed.db.write_transaction() as conn:
        conn.execute(text("UPDATE bookmark_sources SET sync_mode='mirror'"))
    return store


def consolidation_selection(seed, pairs):
    """Express the same explicit row/GUID/tag selection as the review artifact."""
    from src.flowinone.bookmarks.consolidate import _capture
    from src.flowinone.resource_library.canonical import normalize_resource_url
    cases = []
    with seed.db.engine.connect() as conn:
        for old_index, keep_index in pairs:
            old_base, keep_base = seed.baseline['bookmarks'][old_index], seed.baseline['bookmarks'][keep_index]
            old = _capture(conn, old_base['catalog_id'], old_base['resource_id'])
            keep = _capture(conn, keep_base['catalog_id'], keep_base['resource_id'])
            ob, kb = old['bindings'][0], keep['bindings'][0]
            cases.append(dict(
                retire_catalog_item_id=old_base['catalog_id'], retire_resource_id=old_base['resource_id'],
                keep_catalog_item_id=keep_base['catalog_id'], keep_resource_id=keep_base['resource_id'],
                keep_bindings=[ob['id'], kb['id']], rebind_binding_id=ob['id'],
                keep_guids=[ob['guid'], kb['guid']], keep_chrome_ids=[ob['chrome_id'], kb['chrome_id']],
                old_applied_url=ob['applied_url'], canonical_url_after=normalize_resource_url(seed.nodes[keep_index]['url']),
                raw_chrome_urls_unchanged={seed.nodes[i]['guid']:seed.nodes[i]['url'] for i in (old_index, keep_index)},
                current_folder_paths_after=sorted({ob['folder_path'], kb['folder_path']}),
                catalog_tags_after=old['catalog_tags']+keep['catalog_tags'],
                resource_tags_after=old['resource_tags']+keep['resource_tags'],
                description_nonempty_to_preserve=list(dict.fromkeys(v for v in
                    (keep['catalog'][0]['description'], old['catalog'][0]['description']) if v))))
    return {'cases':cases}


def ready_consolidation(seeded, monkeypatch, tmp_path, *, multiple=False):
    urls = ('https://example.com/old', 'https://example.com/target')
    if multiple:
        urls += ('https://example.com/old2', 'https://example.com/target2')
    seed = seeded(urls)
    store = enable_mirror(seed, monkeypatch, tmp_path)
    with seed.db.write_transaction() as conn:
        conn.execute(text('DELETE FROM item_user_state'))
        conn.execute(text('DELETE FROM catalog_events'))
    # Current GUIDs converge, without modifying the target owner's identity.
    for i in range(0, len(urls), 2):
        seed.nodes[i]['url'] = seed.nodes[i+1]['url']
    write_nodes(seed)
    assert seed.sync.sync(('bookmarks',))['bookmarks']['identity_conflicts'] == len(urls)//2
    pairs = [(i, i+1) for i in range(0, len(urls), 2)]
    return seed, store, consolidation_selection(seed, pairs)


def apply_consolidation(seed, plan):
    from src.flowinone.bookmarks.consolidate import apply_plan as consolidate
    with seed.db.engine.connect() as conn:
        conn.exec_driver_sql('BEGIN IMMEDIATE')
        try:
            result = consolidate(conn, plan, seed.path)
            conn.commit()
            return result
        except Exception:
            conn.rollback()
            raise


def test_reviewed_consolidation_keeps_owner_guids_tags_histories_and_images(seeded, monkeypatch, tmp_path):
    from src.flowinone.bookmarks.consolidate import build_plan as consolidate_preview
    from src.flowinone.bookmarks.mirror import maintain_mirror_cache
    seed, store, selection = ready_consolidation(seeded, monkeypatch, tmp_path)
    old_c, old_r = seed.cid, seed.rid
    keep_c, keep_r = selection['cases'][0]['keep_catalog_item_id'], selection['cases'][0]['keep_resource_id']
    # Preserve multiple placements and both title aliases across later syncs.
    folder = seed.payload['roots']['bookmark_bar']['children'][0]
    folder['children'] = [{'type':'folder','name':'Moved','guid':str(uuid.uuid4()),'children':[seed.nodes[0]]}, seed.nodes[1]]
    write_nodes(seed)
    seed.sync.sync(('bookmarks',))
    selection = consolidation_selection(seed, [(0,1)])
    before_chrome = seed.path.read_bytes()
    with seed.db.write_transaction() as conn:
        bid = selection['cases'][0]['keep_bindings'][1]
        conn.execute(text('UPDATE bookmark_bindings SET url_revision=1 WHERE id=:id'), {'id':bid})
        conn.execute(text("""INSERT INTO bookmark_url_history(id,binding_id,old_url,new_url,revision,changed_at)
            VALUES(:id,:bid,'https://example.com/prior','https://example.com/target',1,'2026-01-01')"""),
            {'id':uuid.uuid4().hex,'bid':bid})
    with seed.db.engine.connect() as conn:
        before = {b['id']:dict(b) for b in conn.execute(text('SELECT * FROM bookmark_bindings')).mappings()}
        histories = [dict(x) for x in conn.execute(text('SELECT * FROM bookmark_url_history')).mappings()]
        source_origins = [dict(x) for x in conn.execute(text('SELECT * FROM resource_origins')).mappings()]
        plan = consolidate_preview(conn, seed.path, selection)
    image = tmp_path/'mirror-thumbs'/'target.webp';image.write_bytes(b'retain image')
    target = store.register_bookmark(seed.nodes[1]['url'], 'target')
    store.record_thumbnail(target.media_id, str(image), provider='metadata', source_url=None, width=10, height=10)
    stale = store.register_bookmark('https://example.com/old','old')
    stale_image = tmp_path/'mirror-thumbs'/'stale.webp';stale_image.write_bytes(b'obsolete')
    store.record_thumbnail(stale.media_id, str(stale_image), provider='metadata', source_url=None, width=10, height=10)
    result = apply_consolidation(seed, plan)
    assert result['consolidated_pairs'] == 1
    cleanup = maintain_mirror_cache(seed.db, store, deleted_content=True)
    assert cleanup['deleted_media'] >= 1 and not cleanup['errors']
    assert image.read_bytes() == b'retain image' and not stale_image.exists()
    with seed.db.engine.connect() as conn:
        assert conn.execute(text('SELECT id FROM catalog_items')).scalars().all() == [keep_c]
        assert conn.execute(text('SELECT id FROM resources')).scalars().all() == [keep_r]
        after = {b['id']:dict(b) for b in conn.execute(text('SELECT * FROM bookmark_bindings')).mappings()}
        assert set(before) == set(after)
        for bid, b in before.items():
            assert all(b[k] == after[bid][k] for k in ('guid','chrome_id','date_added','folder_path','title'))
            assert after[bid]['status'] == 'matched' and after[bid]['catalog_item_id'] == keep_c
        assert {x['resource_id'] for x in conn.execute(text('SELECT * FROM chrome_bookmark_nodes')).mappings()} == {keep_r}
        after_history = [dict(x) for x in conn.execute(text('SELECT * FROM bookmark_url_history')).mappings()]
        assert all(h in after_history for h in histories) and len(after_history) == len(histories)+1
        origins = {x['id']:dict(x) for x in conn.execute(text('SELECT * FROM resource_origins')).mappings()}
        for o in source_origins:
            assert origins[o['id']] == {**o, 'resource_id':keep_r}
        for table, col in (('catalog_item_tags','catalog_item_id'),('resource_tags','resource_id')):
            actual={(r['tag_id'],r['source']) for r in conn.execute(text(f'SELECT * FROM {table}')).mappings()}
            expected={(r.get('tag_id',r.get('id')),r['source']) for r in selection['cases'][0][('catalog' if col=='catalog_item_id' else 'resource')+'_tags_after']}
            assert actual == expected
        assert not conn.execute(text('SELECT 1 FROM catalog_fts WHERE catalog_item_id=:id'),{'id':old_c}).first()
        assert not conn.execute(text('SELECT 1 FROM resource_fts WHERE resource_id=:id'),{'id':old_r}).first()
        assert not conn.exec_driver_sql('PRAGMA foreign_key_check').all()
    assert seed.path.read_bytes() == before_chrome
    seed.sync.sync(('bookmarks',))
    with seed.db.engine.connect() as conn:
        assert conn.execute(text('SELECT title FROM catalog_items')).scalar() == seed.nodes[1]['name']
        assert conn.execute(text('SELECT COUNT(*) FROM bookmark_url_history')).scalar() == len(histories)+1
        raw = conn.execute(text("SELECT metadata_json FROM catalog_origins WHERE source_kind='bookmarks' AND source_key=:key"),
                           {'key':'chrome-bookmark:'+selection['cases'][0]['rebind_binding_id']}).scalar()
        assert json.loads(raw)['consolidated_from'] == {
            'catalog_item_id':old_c, 'resource_id':old_r, 'resource_original_url':'https://example.com/old'}
    # Removing one GUID keeps the owner; removing the final one deletes it.
    folder['children'] = [seed.nodes[1]];write_nodes(seed)
    seed.sync.sync(('bookmarks',))
    with seed.db.engine.connect() as conn:
        assert conn.execute(text('SELECT id FROM catalog_items')).scalar() == keep_c
    folder['children'] = [];write_nodes(seed)
    seed.sync.sync(('bookmarks',))
    with seed.db.engine.connect() as conn:
        assert conn.execute(text('SELECT COUNT(*) FROM catalog_items')).scalar() == 0
    assert not image.exists()


def test_consolidation_preview_rejects_changes_and_never_writes(seeded, monkeypatch, tmp_path):
    from scripts.bookmark_consolidate import preview as consolidate_preview
    seed, store, selection = ready_consolidation(seeded, monkeypatch, tmp_path)
    files = [seed.db.path, Path(str(seed.db.path)+'-wal'), Path(str(seed.db.path)+'-shm'), seed.path]
    before = {p:p.read_bytes() for p in files if p.exists()}
    plan = consolidate_preview(seed.db.path, seed.path, selection)
    assert all(p.read_bytes() == data for p,data in before.items())
    edited = copy.deepcopy(plan);edited['cases'][0]['description_after'] = 'edited'
    with pytest.raises(ValueError, match='edited'):
        apply_consolidation(seed, edited)
    with seed.db.write_transaction() as conn:
        conn.execute(text('UPDATE catalog_items SET description=\'new description\' WHERE id=:id'),{'id':seed.cid})
    with pytest.raises(ValueError, match='descriptions changed'):
        apply_consolidation(seed, plan)
    with seed.db.engine.connect() as conn:
        assert conn.execute(text('SELECT COUNT(*) FROM catalog_items')).scalar() == 2


@pytest.mark.parametrize('change', ('favorite','independent_origin','new_tag','new_chrome_url'))
def test_consolidation_refuses_unreviewed_state_or_identity(seeded, monkeypatch, tmp_path, change):
    from src.flowinone.bookmarks.consolidate import build_plan as consolidate_preview
    seed, store, selection = ready_consolidation(seeded, monkeypatch, tmp_path)
    with seed.db.engine.connect() as conn:
        plan = consolidate_preview(conn, seed.path, selection)
    if change == 'favorite':
        CatalogService(seed.db).record_event(seed.cid, 'favorite')
    elif change == 'independent_origin':
        with seed.db.write_transaction() as conn:
            conn.execute(text("UPDATE resource_origins SET source='manual' WHERE resource_id=:id"),{'id':seed.rid})
    elif change == 'new_tag':
        seed.service.replace_tags(seed.rid, ['new unreviewed tag'])
    else:
        seed.nodes[0]['url']='https://example.com/changed';write_nodes(seed)
    with pytest.raises(ValueError):
        apply_consolidation(seed, plan)
    with seed.db.engine.connect() as conn:
        assert conn.execute(text('SELECT COUNT(*) FROM resources')).scalar() == 2
        assert conn.execute(text("SELECT COUNT(*) FROM bookmark_bindings WHERE status='conflict'")).scalar() == 1


def test_consolidation_late_chrome_change_rolls_back_the_whole_batch(seeded, monkeypatch, tmp_path):
    import src.flowinone.bookmarks.consolidate as consolidation
    seed, store, selection = ready_consolidation(seeded, monkeypatch, tmp_path, multiple=True)
    with seed.db.engine.connect() as conn:
        plan = consolidation.build_plan(conn, seed.path, selection)
    real_read = consolidation.read_bookmarks
    calls = 0
    def change_after_writes(path):
        nonlocal calls
        calls += 1
        if calls == 2:
            seed.nodes[0]['name']='Changed during consolidation';write_nodes(seed)
        return real_read(path)
    monkeypatch.setattr(consolidation, 'read_bookmarks', change_after_writes)
    with pytest.raises(ValueError, match='Chrome changed'):
        apply_consolidation(seed, plan)
    with seed.db.engine.connect() as conn:
        assert conn.execute(text('SELECT COUNT(*) FROM catalog_items')).scalar() == 4
        assert conn.execute(text('SELECT COUNT(*) FROM resources')).scalar() == 4
        assert conn.execute(text("SELECT COUNT(*) FROM bookmark_bindings WHERE status='conflict'")).scalar() == 2
        assert conn.execute(text('SELECT COUNT(*) FROM bookmark_url_history')).scalar() == 0


def test_mirror_delete_last_source_cascades_state_search_and_cache(seeded,monkeypatch,tmp_path):
    seed = seeded()
    store = enable_mirror(seed,monkeypatch,tmp_path)
    assert seed.sync.sync(('bookmarks',))['bookmarks']['status']=='complete'
    lookup = store.register_bookmark(seed.nodes[0]['url'],'cached')
    image = tmp_path / 'mirror-thumbs' / 'old.webp'
    image.write_bytes(b'image')
    store.record_thumbnail(lookup.media_id,str(image),provider='metadata',source_url=None,width=10,height=10)
    seed.nodes.clear();write_nodes(seed)
    result = seed.sync.sync(('bookmarks',))['bookmarks']
    assert result['status']=='complete'
    assert result['deleted_bindings']==result['deleted_catalog']==result['deleted_resources']==1
    with seed.db.engine.connect() as conn:
        for table in ('catalog_items','resources','bookmark_bindings','chrome_bookmark_nodes','catalog_origins',
                      'resource_origins','catalog_item_tags','resource_tags','item_user_state','catalog_events','catalog_fts','resource_fts'):
            assert conn.execute(text('SELECT count(*) FROM '+table)).scalar()==0,table
        assert not conn.exec_driver_sql('PRAGMA foreign_key_check').all()
    with store.connect() as conn:
        for table in ('media_items','thumbnails','thumbnail_jobs'):
            assert conn.execute('SELECT count(*) FROM '+table).fetchone()[0]==0
    assert not image.exists()


def test_mirror_dedup_then_url_change_preserves_surviving_row_and_user_metadata(seeded,monkeypatch,tmp_path):
    seed = seeded(('https://example.com/old','https://example.com/old'))
    enable_mirror(seed,monkeypatch,tmp_path)
    seed.nodes.pop();seed.nodes[0]['url']='https://example.com/new';seed.nodes[0]['name']='Renamed'
    seed.payload['roots']['bookmark_bar']['children'][0]['name']='Moved folder'
    write_nodes(seed)
    assert seed.sync.sync(('bookmarks',))['bookmarks']['status']=='complete'
    with seed.db.engine.connect() as conn:
        assert conn.execute(text('SELECT id FROM catalog_items')).scalars().all()==[seed.cid]
        assert conn.execute(text('SELECT id FROM resources')).scalars().all()==[seed.rid]
        assert conn.execute(text('SELECT canonical_url FROM resources')).scalar()=='https://example.com/new'
        assert conn.execute(text('SELECT title FROM catalog_items')).scalar()=='Renamed'
        assert conn.execute(text('SELECT status FROM bookmark_bindings')).scalar()=='matched'
        assert conn.execute(text('SELECT favorite FROM item_user_state')).scalar()==1
        assert conn.execute(text("SELECT count(*) FROM resource_tags WHERE source='user'")).scalar()==1
        assert conn.execute(text("SELECT count(*) FROM catalog_tags t JOIN catalog_item_tags x ON x.tag_id=t.id WHERE x.source='folder' AND t.name='folder:Moved folder'")).scalar()==1
        assert conn.execute(text("SELECT count(*) FROM catalog_fts WHERE catalog_fts MATCH 'Renamed'")).scalar()==1
    assert seed.sync.sync(('bookmarks',))['bookmarks']['status']=='complete'
    with seed.db.engine.connect() as conn:
        assert conn.execute(text('SELECT count(*) FROM bookmark_url_history')).scalar()==1


def test_mirror_replaying_same_snapshot_keeps_resource_revision(seeded, monkeypatch, tmp_path):
    from src.flowinone.catalog.watch import CatalogSourceWatcher, _resource_signature
    from src.flowinone.resource_library.jobs import JobQueue

    seed = seeded(('https://example.com/article', 'https://example.com/article/'))
    enable_mirror(seed, monkeypatch, tmp_path)
    assert seed.sync.sync(('bookmarks',))['bookmarks']['status'] == 'complete'
    watcher = CatalogSourceWatcher(
        seed.db, signatures={'resources': lambda: _resource_signature(seed.db)}, debounce_seconds=0,
    )
    watcher.set_enabled(True)
    original = watcher.process_once()['sources']['resources']
    catalog = CatalogService(seed.db)
    revision = catalog.catalog_revision()
    with seed.db.engine.connect() as conn:
        assert conn.exec_driver_sql("SELECT COUNT(DISTINCT resource_id) FROM chrome_bookmark_nodes").scalar_one() == 1
        assert conn.exec_driver_sql("""
            SELECT COUNT(DISTINCT json_extract(metadata_json, '$.thumbnail_ref'))
            FROM catalog_origins WHERE source_kind='bookmarks' AND stale=0
        """).scalar_one() == 2
        media_id = conn.exec_driver_sql("SELECT thumbnail_media_id FROM resources").scalar_one()

    replay = seed.sync.sync(('bookmarks',))['bookmarks']
    assert replay['status'] == 'complete'
    assert 'cache_cleanup' not in replay
    assert catalog.catalog_revision() == revision
    with seed.db.write_transaction() as conn:
        conn.exec_driver_sql("""
            UPDATE catalog_sync_state SET synced_at='2000-01-01T00:00:00+00:00' WHERE source_kind='bookmarks'
        """)
    assert seed.sync.sync(('bookmarks',))['bookmarks']['synced_at'] > '2000-01-01T00:00:00+00:00'
    assert catalog.catalog_revision() == revision
    assert watcher.process_once()['sources']['resources'] == original
    assert JobQueue(seed.db).counts() == {}
    with seed.db.engine.connect() as conn:
        assert conn.exec_driver_sql("SELECT thumbnail_media_id FROM resources").scalar_one() == media_id

    seed.payload['roots']['bookmark_bar']['children'][0]['name'] = 'Moved folder'
    write_nodes(seed)
    assert seed.sync.sync(('bookmarks',))['bookmarks']['status'] == 'complete'
    assert watcher.process_once()['sources']['resources']['state'] == 'queued'
    assert JobQueue(seed.db).counts() == {'pending': 1}
    with seed.db.engine.connect() as conn:
        assert conn.exec_driver_sql("""
            SELECT t.name FROM tags t JOIN resource_tags rt ON rt.tag_id=t.id
            WHERE rt.source='chrome_folder'
        """).scalars().all() == ['Moved folder']


@pytest.mark.parametrize('title,url,mode,expected', [
    ('AI Reviews Machine Learning', '', 'general', ('機器學習',)),
    ('示例藝名', '', 'nsfw', ('示例藝名',)),
    ('示例藝名', '', 'general', ()),
    ('示例系列', '', 'general', ('系列:示例系列',)),
    ('sampleartist', '', 'general', ()),
    ('Chair Design', 'https://calendar.google.com.example.org/?q=python', 'general', ()),
    ('情感投資的秘密', '', 'general', ()),
    ('出國留學 · AI翻譯', '', 'nsfw', ()),
    ('Live session', 'https://youtu.be/example', 'general', ()),
    ('Notes on Linear Algebra', '', 'general', ('線性代數',)),
    ('面試時被問上份工作薪水', '', 'general', ('面試談薪',)),
    ('图像处理基础', '', 'general', ('圖像處理',)),
    ('Math notes | by 資料分析那些事', 'https://medium.com/@data-analysis/math-notes', 'general', ()),
    ('[畫室 (範例甲)] 作品標題', 'https://comic.test/albums-index-aid-100.html', 'nsfw',
     ('漫畫社團:畫室', '漫畫署名:範例甲')),
    ('［範例甲］另一部作品', 'https://www.comic.test/albums-index-aid-101.html', 'nsfw', ('漫畫署名:範例甲',)),
    ('[Fantia] [漢化] 作品標題', 'https://comic.test/albums-index-aid-100.html', 'nsfw', ()),
    ('[General] Reference Notes', 'https://example.org/notes', 'nsfw', ()),
])
def test_bookmark_auto_tags_require_topic_evidence(title, url, mode, expected):
    from src.flowinone.bookmarks.auto_tags import infer_bookmark_tags

    assert set(infer_bookmark_tags((title,), (url,), mode=mode)) == set(expected)


def test_mirror_import_recalculates_only_generated_bookmark_tags(seeded, monkeypatch, tmp_path):
    from src.flowinone.bookmarks.auto_tags import AUTO_TAG_SOURCE
    from src.flowinone.catalog.classification import ClassificationService

    seed = seeded()
    enable_mirror(seed, monkeypatch, tmp_path)
    seed.nodes.append({**seed.nodes[0], 'id': '101', 'guid': str(uuid.uuid4()),
                       'url': 'https://example.com/new', 'name': 'sampleartist — AI generated'})
    write_nodes(seed)
    assert seed.sync.sync(('bookmarks',))['bookmarks']['status'] == 'complete'
    with seed.db.engine.connect() as conn:
        item_id = conn.execute(text("SELECT id FROM catalog_items WHERE title='sampleartist — AI generated'")).scalar_one()

    def links():
        with seed.db.engine.connect() as conn:
            return {(name, source) for name, source in conn.execute(text('''
                SELECT t.name,it.source FROM catalog_item_tags it JOIN catalog_tags t ON t.id=it.tag_id
                WHERE it.catalog_item_id=:id AND it.source IN ('user',:auto)
            '''), {'id': item_id, 'auto': AUTO_TAG_SOURCE})}

    assert links() == {('sampleartist', AUTO_TAG_SOURCE), ('AI 生成作品', AUTO_TAG_SOURCE)}
    ClassificationService(seed.db).replace_tags(item_id, ['sampleartist', '我的標籤'])
    seed.nodes[-1]['name'] = 'Deep Learning Study Notes'
    root = seed.payload['roots']['bookmark_bar']
    root['children'].append(seed.nodes.pop())
    write_nodes(seed)
    assert seed.sync.sync(('bookmarks',))['bookmarks']['status'] == 'complete'
    expected = {('sampleartist', 'user'), ('我的標籤', 'user'), ('深度學習', AUTO_TAG_SOURCE)}
    assert links() == expected
    assert CatalogService(seed.db).get(item_id)['browse_mode'] == 'general'
    replay = seed.sync.sync(('bookmarks',))['bookmarks']
    assert replay['snapshot_reused'] and not replay['data_changed']
    assert links() == expected

    # A previously synchronized deployment gets tags even if Chrome has not changed.
    with seed.db.write_transaction() as conn:
        conn.execute(text('DELETE FROM runtime_state WHERE component=:auto'), {'auto': AUTO_TAG_SOURCE})
        conn.execute(text('DELETE FROM catalog_item_tags WHERE source=:auto'), {'auto': AUTO_TAG_SOURCE})
    backfill = seed.sync.sync(('bookmarks',))['bookmarks']
    assert backfill['snapshot_reused'] and backfill['data_changed']
    assert links() == expected


def test_runtime_bookmark_recommendations_follow_a_synced_folder_move(seeded, monkeypatch, tmp_path):
    from src.flowinone.catalog.discovery import DiscoveryService
    from src.flowinone.catalog.query import CatalogQuery

    seed = seeded()
    enable_mirror(seed, monkeypatch, tmp_path)
    root = seed.payload['roots']['bookmark_bar']
    hin = root['children'][0]

    def node(number, title):
        return {**seed.nodes[0], 'id': str(number), 'guid': str(uuid.uuid4()),
                'url': f'https://example.com/estuary/{number}', 'name': title}

    nsfw = node(101, 'Coastal Estuary Hydrology Atlas')
    moved = node(102, 'Coastal Estuary Hydrology Notes')
    general = node(103, 'Coastal Estuary Hydrology Survey')
    temp = {'type': 'folder', 'name': 'temp', 'guid': str(uuid.uuid4()), 'children': [moved]}
    entr = {'type': 'folder', 'name': 'ENTR', 'guid': str(uuid.uuid4()), 'children': [temp, general]}
    hin['children'].append(nsfw)
    root['children'].append(entr)
    write_nodes(seed)
    assert seed.sync.sync(('bookmarks',))['bookmarks']['status'] == 'complete'
    with seed.db.engine.connect() as conn:
        ids = dict(conn.execute(text('SELECT guid,catalog_item_id FROM bookmark_bindings')).all())
    nsfw_id, moved_id, general_id = (ids[n['guid']] for n in (nsfw, moved, general))
    service = DiscoveryService(seed.db)
    nsfw_scope, general_scope = (CatalogQuery.create(mode=m, sources=['bookmarks']) for m in ('nsfw', 'general'))

    def targets(item_id, scope):
        return [item['id'] for item in service.related_items(item_id, context=scope)]

    assert targets(nsfw_id, nsfw_scope) == []
    assert targets(moved_id, general_scope) == [general_id]
    entr['children'].remove(temp)
    hin['children'].append(temp)
    write_nodes(seed)
    result = seed.sync.sync(('bookmarks',))['bookmarks']
    assert result['status'] == 'complete' and result['new_bindings'] == result['deleted_bindings'] == 0
    assert targets(nsfw_id, nsfw_scope) == [moved_id]
    assert targets(moved_id, nsfw_scope) == [nsfw_id]
    assert targets(moved_id, general_scope) == [] and targets(general_id, general_scope) == []


def test_bookmark_folder_tags_never_drive_recommendations(seeded, monkeypatch, tmp_path):
    from src.flowinone.catalog.classification import ClassificationService
    from src.flowinone.catalog.discovery import DiscoveryService
    from src.flowinone.catalog.query import CatalogQuery

    seed = seeded()
    enable_mirror(seed, monkeypatch, tmp_path)
    root = seed.payload['roots']['bookmark_bar']
    template = seed.nodes[0]
    folder_only = {**template, 'id': '30', 'guid': str(uuid.uuid4()),
                   'url': 'https://example.com/anchor', 'name': 'Crimson Glass'}
    unrelated = {**template, 'id': '31', 'guid': str(uuid.uuid4()),
                 'url': 'https://other.example/unrelated', 'name': 'Seismic Faults'}
    music = {'type': 'folder', 'name': 'Music', 'guid': str(uuid.uuid4()), 'children': [folder_only, unrelated]}
    root['children'].append(music)
    for number in range(40, 56):
        root['children'].append({**template, 'id': str(number), 'guid': str(uuid.uuid4()),
                                 'url': f'https://example.com/matrix/{number}',
                                 'name': f'Linear Algebra Matrix Proof {number}'})
    write_nodes(seed)
    assert seed.sync.sync(('bookmarks',))['bookmarks']['status'] == 'complete'
    with seed.db.engine.connect() as conn:
        ids = dict(conn.execute(text('SELECT guid,catalog_item_id FROM bookmark_bindings')).all())
    anchor, other = (ids[node['guid']] for node in (folder_only, unrelated))
    content = ids[root['children'][-1]['guid']]
    scope = CatalogQuery.create(mode='general', sources=['bookmarks'])
    catalog, discovery = CatalogService(seed.db), DiscoveryService(seed.db)
    assert 'folder:Music' in catalog.get(anchor)['tags']
    assert not {'音樂', 'Music'} & set(catalog.get(anchor)['tags'])
    # Content discovery reaches 15 even when the user didn't specify a cap.
    assert len(discovery.related_items(content, context=scope)) == 15
    classifier = ClassificationService(seed.db)
    classifier.replace_tags(anchor, ['folder:Shared'])
    classifier.replace_tags(other, ['folder:Shared'])
    assert discovery.related_items(anchor, context=scope) == []

    music['name'] = '未整理'
    write_nodes(seed)
    assert seed.sync.sync(('bookmarks',))['bookmarks']['status'] == 'complete'
    assert {'folder:Shared', 'folder:未整理'} <= set(catalog.get(anchor)['tags'])
    assert 'folder:Music' not in catalog.get(anchor)['tags']
    assert discovery.related_items(anchor, context=scope) == []


def test_mirror_updates_only_added_renamed_moved_and_removed_nodes(seeded, monkeypatch, tmp_path):
    seed = seeded(tuple(f'https://example.com/{name}' for name in ('rename', 'move', 'remove', 'keep')))
    store = enable_mirror(seed, monkeypatch, tmp_path)
    assert seed.sync.sync(('bookmarks',))['bookmarks']['status'] == 'complete'
    catalog = CatalogService(seed.db)
    revision = catalog.catalog_revision()

    def nodes():
        with seed.db.engine.connect() as conn:
            return {row['guid']: dict(row) for row in conn.exec_driver_sql(
                "SELECT rowid, * FROM chrome_bookmark_nodes"
            ).mappings()}

    before = nodes()
    rename, move, remove, keep = seed.nodes
    rename['name'] = 'Renamed document'
    added = {**remove, 'guid': str(uuid.uuid4()), 'url': 'https://example.com/added'}
    # Chrome can reuse the numeric ID of the node removed in this same snapshot.
    seed.nodes[:] = [rename, keep, added, {'type': 'folder', 'name': 'Destination',
                                          'guid': str(uuid.uuid4()), 'children': [move]}]
    write_nodes(seed)
    sync = seed.sync.sync(('bookmarks',))['bookmarks']
    assert sync['status'] == 'complete'
    assert sync['new_bindings'] == sync['deleted_bindings'] == 1
    after = nodes()
    assert after[keep['guid']] == before[keep['guid']]
    assert after[rename['guid']]['rowid'] == before[rename['guid']]['rowid']
    assert after[rename['guid']]['title'] == 'Renamed document'
    assert after[move['guid']]['rowid'] == before[move['guid']]['rowid']
    assert after[move['guid']]['folder_path'].endswith(' / Destination')
    assert after[added['guid']]['chrome_id'] == remove['id']
    assert remove['guid'] not in after
    assert catalog.catalog_revision() != revision

    # A committed mirror can reuse its nodes even if cache maintenance needs
    # to be retried after interruption or after replacing the thumbnail DB.
    store.set_state('chrome_mirror_snapshot', '')
    revision = catalog.catalog_revision()
    assert 'cache_cleanup' in seed.sync.sync(('bookmarks',))['bookmarks']
    assert catalog.catalog_revision() == revision
    assert nodes() == after

    # Chrome can update file metadata while leaving the projected nodes intact.
    seed.payload['roots']['bookmark_bar']['date_modified'] = '13300000000001000'
    write_nodes(seed)
    assert seed.sync.sync(('bookmarks',))['bookmarks']['status'] == 'complete'
    assert catalog.catalog_revision() == revision
    assert nodes() == after


def test_mirror_scopes_deleted_alias_to_shared_resource_and_keeps_referenced_thumbnail(seeded, monkeypatch, tmp_path):
    seed = seeded(('https://example.com/shared', 'https://example.com/shared/', 'https://example.com/unrelated'))
    store = enable_mirror(seed, monkeypatch, tmp_path)
    assert seed.sync.sync(('bookmarks',))['bookmarks']['status'] == 'complete'
    removed, survivor, unrelated = seed.nodes
    with seed.db.write_transaction() as conn:
        route = conn.execute(text("""
            SELECT json_extract(o.metadata_json, '$.thumbnail_ref')
            FROM bookmark_bindings b JOIN catalog_origins o
              ON o.source_kind='bookmarks' AND o.source_key='chrome-bookmark:' || b.id
            WHERE b.guid=:guid
        """), {'guid': removed['guid']}).scalar_one()
        other_item = conn.execute(text("SELECT catalog_item_id FROM bookmark_bindings WHERE guid=:guid"),
                                  {'guid': unrelated['guid']}).scalar_one()
        conn.execute(text("UPDATE catalog_items SET thumbnail_ref=:route WHERE id=:id"),
                     {'id': other_item, 'route': route})
        conn.execute(text("UPDATE bookmark_bindings SET last_seen_at='sentinel' WHERE guid=:guid"),
                     {'guid': unrelated['guid']})
    registered = []
    register = store.register_bookmark

    def track(url, *args, **kwargs):
        registered.append(url)
        return register(url, *args, **kwargs)

    monkeypatch.setattr(store, 'register_bookmark', track)
    seed.nodes[:] = [survivor, unrelated]
    write_nodes(seed)
    assert seed.sync.sync(('bookmarks',))['bookmarks']['status'] == 'complete'
    assert registered == [survivor['url']]
    with seed.db.engine.connect() as conn:
        assert conn.execute(text("SELECT resource_id FROM bookmark_bindings WHERE guid=:guid"),
                            {'guid': survivor['guid']}).scalar_one() == seed.rid
        assert conn.execute(text("SELECT last_seen_at FROM bookmark_bindings WHERE guid=:guid"),
                            {'guid': unrelated['guid']}).scalar_one() == 'sentinel'
        assert conn.execute(text("SELECT favorite FROM item_user_state WHERE catalog_item_id=:id"),
                            {'id': seed.cid}).scalar_one() == 1
    with store.connect() as conn:
        assert conn.execute("SELECT 1 FROM media_items WHERE id=?", (route.split('/')[-2],)).fetchone()


def test_source_archive_survives_mirror_folder_and_bound_url_changes_without_writing_chrome(seeded, monkeypatch, tmp_path):
    from src.flowinone.catalog.bookmark_archive import BookmarkArchiveService
    from src.flowinone.catalog.query import CatalogQuery
    seed = seeded()
    enable_mirror(seed, monkeypatch, tmp_path)
    archives = BookmarkArchiveService(seed.db)
    archives.set_archived(seed.cid, True)
    before = seed.path.read_bytes()
    assert seed.sync.sync(('bookmarks',))['bookmarks']['status'] == 'complete'
    assert seed.path.read_bytes() == before
    seed.nodes[0]['url'] = 'https://example.com/new'
    seed.payload['roots']['bookmark_bar']['children'][0]['name'] = 'Moved folder'
    write_nodes(seed)
    moved = seed.path.read_bytes()
    assert seed.sync.sync(('bookmarks',))['bookmarks']['status'] == 'complete'
    assert seed.path.read_bytes() == moved
    assert archives.archived_ids([seed.cid]) == {seed.cid}
    assert CatalogService(seed.db).list(CatalogQuery.create(sources=['bookmarks']))['total_estimate'] == 0
    assert CatalogService(seed.db).list(CatalogQuery.create(sources=['resources']))['total_estimate'] == 1
    archived = CatalogService(seed.db).list(CatalogQuery.create(archive='archived', sources=['bookmarks']))
    assert archived['items'][0]['id'] == seed.cid
    archives.set_archived(seed.cid, False)
    assert CatalogService(seed.db).get(seed.cid)['favorite']


def test_mirror_manual_origin_prevents_content_and_thumbnail_deletion(seeded,monkeypatch,tmp_path):
    seed = seeded();store = enable_mirror(seed,monkeypatch,tmp_path)
    seed.service.create_url('https://example.com/old',enqueue=False)
    assert seed.sync.sync(('bookmarks',))['bookmarks']['status']=='complete'
    media = store.register_bookmark('https://example.com/old','manual')
    image = tmp_path/'mirror-thumbs'/'manual.webp';image.write_bytes(b'keep')
    store.record_thumbnail(media.media_id,str(image),provider='metadata',source_url=None,width=1,height=1)
    seed.nodes.clear();write_nodes(seed)
    assert seed.sync.sync(('bookmarks',))['bookmarks']['status']=='complete'
    with seed.db.engine.connect() as conn:
        assert conn.execute(text('SELECT id FROM resources')).scalar()==seed.rid
        assert conn.execute(text('SELECT id FROM catalog_items')).scalar()==seed.cid
        assert conn.execute(text('SELECT count(*) FROM bookmark_bindings')).scalar()==0
        assert conn.execute(text('SELECT favorite FROM item_user_state')).scalar()==1
    assert image.exists()
    assert store.get_thumbnail_path(media.media_id)==str(image)


def test_mirror_adopts_unbound_and_non_web_nodes_and_removes_gone_legacy(seeded,monkeypatch,tmp_path):
    seed=seeded(('https://example.com/keep','https://example.com/remove'),selected={0})
    enable_mirror(seed,monkeypatch,tmp_path)
    seed.nodes.pop()
    seed.nodes.extend([
        {**seed.nodes[0],'id':'101','guid':str(uuid.uuid4()),'url':'https://example.com/new'},
        {**seed.nodes[0],'id':'102','guid':str(uuid.uuid4()),'url':'chrome://newtab/'},
    ])
    write_nodes(seed)
    result=seed.sync.sync(('bookmarks',))['bookmarks']
    assert result['status']=='complete'
    with seed.db.engine.connect() as conn:
        assert conn.execute(text('SELECT count(*) FROM chrome_bookmark_nodes')).scalar()==3
        assert conn.execute(text('SELECT count(*) FROM bookmark_bindings')).scalar()==2
        assert conn.execute(text('SELECT count(*) FROM resources')).scalar()==2
        assert not conn.execute(text("SELECT id FROM resources WHERE canonical_url='https://example.com/remove'")).scalar()
        assert conn.execute(text("SELECT unsupported_reason FROM chrome_bookmark_nodes WHERE url='chrome://newtab/'")).scalar()
        assert not conn.execute(text("SELECT 1 FROM catalog_origins WHERE source_kind='bookmarks' AND source_key NOT LIKE 'chrome-bookmark:%'")).scalar()


def test_mirror_collision_keeps_two_rows_without_merging(seeded,monkeypatch,tmp_path):
    seed=seeded(('https://example.com/one','https://example.com/two'))
    enable_mirror(seed,monkeypatch,tmp_path)
    seed.nodes[0]['url']=seed.nodes[1]['url'];write_nodes(seed)
    assert seed.sync.sync(('bookmarks',))['bookmarks']['status']=='complete'
    catalog = CatalogService(seed.db)
    revision = catalog.catalog_revision()
    replay = seed.sync.sync(('bookmarks',))['bookmarks']
    assert replay['identity_conflicts'] == 1
    assert catalog.catalog_revision() == revision
    with seed.db.engine.connect() as conn:
        assert conn.execute(text('SELECT count(*) FROM catalog_items')).scalar()==2
        assert conn.execute(text('SELECT count(*) FROM resources')).scalar()==2
        assert conn.execute(text("SELECT count(*) FROM bookmark_bindings WHERE conflict_reason='target_url_already_owned'")).scalar()==1
        assert conn.execute(text('SELECT count(*) FROM chrome_bookmark_nodes')).scalar()==2
        assert conn.execute(text('SELECT favorite FROM item_user_state')).scalar()==1


def test_mirror_malformed_or_missing_source_cannot_delete(seeded,monkeypatch,tmp_path):
    seed=seeded();store=enable_mirror(seed,monkeypatch,tmp_path)
    assert seed.sync.sync(('bookmarks',))['bookmarks']['status']=='complete'
    before=protected(seed)
    seed.path.write_text(json.dumps({'roots':{}}))
    assert seed.sync.sync(('bookmarks',))['bookmarks']['status']=='failed'
    assert protected(seed)==before
    seed.path.unlink()
    assert seed.sync.sync(('bookmarks',))['bookmarks']['status']=='failed'
    with seed.db.engine.connect() as conn:
        assert conn.execute(text('SELECT count(*) FROM resources')).scalar()==1
        assert conn.execute(text('SELECT count(*) FROM bookmark_bindings')).scalar()==1
    with store.connect() as conn:
        assert conn.execute('SELECT count(*) FROM media_items').fetchone()[0]==1


def test_mirror_auto_watcher_is_bookmark_only_and_queues_first_snapshot(seeded,monkeypatch,tmp_path):
    from src.flowinone.catalog.watch import CatalogSourceWatcher
    seed=seeded();enable_mirror(seed,monkeypatch,tmp_path)
    watcher=CatalogSourceWatcher(seed.db,signatures={'bookmarks':lambda:'first','local':lambda:pytest.fail('unrelated scan')})
    assert watcher.process_once()['enabled'] is True
    with seed.db.engine.connect() as conn:
        assert conn.execute(text("SELECT count(*) FROM processing_jobs WHERE job_type='catalog_sync'")).scalar()==1
    assert watcher.process_once()['enabled'] is True
    watcher.set_enabled(False)
    assert watcher.process_once()['enabled'] is False


def test_mirror_watcher_only_queues_node_changes_and_reuses_file_observation(seeded, monkeypatch, tmp_path):
    from src.flowinone.bookmarks import backfill
    from src.flowinone.catalog import watch
    from src.flowinone.resource_library.jobs import JobQueue
    from src.flowinone.resource_library.worker import ResourceWorker

    seed = seeded()
    enable_mirror(seed, monkeypatch, tmp_path)
    assert seed.sync.sync(("bookmarks",))["bookmarks"]["status"] == "complete"
    monkeypatch.setattr(watch, "CHROME_BOOKMARK_PATH", str(seed.path))
    reads = []
    read_bookmarks = backfill.read_bookmarks

    def counted(path):
        reads.append(path)
        return read_bookmarks(path)

    monkeypatch.setattr(backfill, "read_bookmarks", counted)
    watcher = watch.CatalogSourceWatcher(seed.db, debounce_seconds=0)
    queue = JobQueue(seed.db)
    worker = ResourceWorker(seed.db)
    revision = CatalogService(seed.db).catalog_revision()
    assert watcher.process_once()["sources"]["bookmarks"]["state"] == "watching"
    assert queue.counts() == {}
    assert reads == [seed.path]

    seed.payload["checksum"] = "file metadata only"
    write_nodes(seed)
    assert watcher.process_once()["sources"]["bookmarks"]["state"] == "watching"
    assert queue.counts() == {}
    assert reads == [seed.path, seed.path]
    assert CatalogService(seed.db).catalog_revision() == revision
    watcher = watch.CatalogSourceWatcher(seed.db, debounce_seconds=0)
    watcher.process_once()
    assert reads == [seed.path, seed.path]

    seed.path.write_text("{")
    assert watcher.process_once()["sources"]["bookmarks"]["state"] == "error"
    assert watcher.process_once()["sources"]["bookmarks"]["state"] == "error"
    assert reads == [seed.path] * 3
    write_nodes(seed)
    assert watcher.process_once()["sources"]["bookmarks"]["state"] == "watching"
    assert queue.counts() == {}

    def sync(number):
        write_nodes(seed)
        assert watcher.process_once()["sources"]["bookmarks"]["state"] == "queued"
        assert worker.run_until_idle() == 1
        assert watcher.process_once()["sources"]["bookmarks"]["state"] == "complete"
        assert queue.counts() == {"complete": number}

    new = dict(seed.nodes[0], id="101", guid=str(uuid.uuid4()), url="https://example.com/added")
    seed.nodes.append(new)
    sync(1)
    new["name"] = "Renamed bookmark"
    sync(2)
    seed.payload["roots"]["bookmark_bar"]["children"][0]["name"] = "Moved folder"
    sync(3)
    with seed.db.engine.connect() as conn:
        assert conn.execute(text("""
            SELECT title, folder_path FROM chrome_bookmark_nodes WHERE guid=:guid
        """), {"guid": new["guid"]}).one() == ("Renamed bookmark", "Bookmarks Bar / Moved folder")
    seed.nodes.remove(new)
    sync(4)
    with seed.db.engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM chrome_bookmark_nodes")).scalar_one() == 1


def test_mirror_watcher_ignores_metadata_during_debounce_and_discards_reverted_edit(seeded, monkeypatch, tmp_path):
    from datetime import datetime, timedelta, timezone

    from src.flowinone.catalog import watch
    from src.flowinone.resource_library.jobs import JobQueue

    class Clock(datetime):
        current = datetime(2026, 11, 24, tzinfo=timezone.utc)

        @classmethod
        def now(cls, tz=None):
            return cls.current.astimezone(tz)

    seed = seeded()
    enable_mirror(seed, monkeypatch, tmp_path)
    assert seed.sync.sync(("bookmarks",))["bookmarks"]["status"] == "complete"
    monkeypatch.setattr(watch, "CHROME_BOOKMARK_PATH", str(seed.path))
    monkeypatch.setattr(watch, "datetime", Clock)
    watcher = watch.CatalogSourceWatcher(seed.db, debounce_seconds=8)
    queue = JobQueue(seed.db)
    watcher.process_once()
    original = seed.nodes[0]["name"]

    seed.nodes[0]["name"] = "Changed temporarily"
    write_nodes(seed)
    first = watcher.process_once()["sources"]["bookmarks"]
    assert first["state"] == "changed"

    Clock.current += timedelta(seconds=4)
    seed.nodes[0]["name"] = original
    write_nodes(seed)
    assert watcher.process_once()["sources"]["bookmarks"]["state"] == "watching"
    assert queue.counts() == {}

    seed.nodes[0]["name"] = "Changed for good"
    write_nodes(seed)
    first = watcher.process_once()["sources"]["bookmarks"]
    Clock.current += timedelta(seconds=5)
    seed.payload["checksum"] = "metadata during debounce"
    write_nodes(seed)
    reobserved = watcher.process_once()["sources"]["bookmarks"]
    assert reobserved["changed_at"] == first["changed_at"]
    assert reobserved["signature"] == first["signature"]
    Clock.current += timedelta(seconds=3)
    queued = watcher.process_once()["sources"]["bookmarks"]
    assert queued["state"] == "queued"

    seed.payload["checksum"] = "metadata while queued"
    write_nodes(seed)
    assert watcher.process_once()["sources"]["bookmarks"]["job_id"] == queued["job_id"]
    assert queue.counts() == {"pending": 1}


def test_mirror_independent_resource_origin_blocks_url_reassignment(seeded,monkeypatch,tmp_path):
    seed=seeded();enable_mirror(seed,monkeypatch,tmp_path)
    seed.service.create_url('https://example.com/old',enqueue=False)
    seed.nodes[0]['url']='https://example.com/new';write_nodes(seed)
    assert seed.sync.sync(('bookmarks',))['bookmarks']['status']=='complete'
    with seed.db.engine.connect() as conn:
        assert conn.execute(text('SELECT canonical_url FROM resources')).scalar()=='https://example.com/old'
        assert conn.execute(text('SELECT conflict_reason FROM bookmark_bindings')).scalar()=='shared_row_other_origin'


def test_mirror_deleted_resource_reclaims_owned_files_but_preserves_shared_paths(seeded,monkeypatch,tmp_path):
    seed=seeded(('https://example.com/drop', 'https://example.com/keep'))
    enable_mirror(seed,monkeypatch,tmp_path)
    assert seed.sync.sync(('bookmarks',))['bookmarks']['status']=='complete'
    own=tmp_path/'content'/'text'/seed.rid/'old.txt';own.parent.mkdir(parents=True);own.write_text('owned')
    shared=own.with_name('shared.txt');shared.write_text('shared')
    orphan=own.parent.with_name('f'*32)/'unrelated.txt';orphan.parent.mkdir();orphan.write_text('unrelated')
    external=tmp_path/'external.txt';external.write_text('external')
    with seed.db.write_transaction() as conn:
        conn.execute(text("UPDATE resources SET thumbnail_path=:path WHERE canonical_url='https://example.com/keep'"),
                     {'path':str(shared)})
    seed.nodes.pop(0);write_nodes(seed)
    assert seed.sync.sync(('bookmarks',))['bookmarks']['status']=='complete'
    assert not own.exists()
    assert shared.exists()
    assert orphan.exists()
    assert external.exists()


def test_mirror_cli_enables_full_profile_without_backup_and_reports_schema(seeded,monkeypatch,tmp_path):
    from scripts.chrome_mirror import main
    from src.file_handler.thumbnails.store import ThumbnailStore
    seed=seeded()
    store=ThumbnailStore(str(tmp_path/'cli-cache.db'),str(tmp_path/'cli-thumbs'))
    monkeypatch.setattr('scripts.chrome_mirror.get_thumbnail_store',lambda:store)
    monkeypatch.setattr('src.file_handler.thumbnails.store.get_thumbnail_store',lambda:store)
    monkeypatch.setattr('src.flowinone.resource_library.database.backup_database',lambda *a:pytest.fail('No backup requested'))
    output=tmp_path/'status.json'
    monkeypatch.setattr('sys.argv',['chrome_mirror.py','enable','--database',str(seed.db.path),'--bookmarks',str(seed.path),'--output',str(output),
                                  '--cache-database',store.db_path,'--cache-dir',store.cache_dir])
    assert main()==0
    report=json.loads(output.read_text())
    assert report['exact_node_match'] and report['db_nodes']==report['chrome_nodes']==1
    assert report['source']['sync_mode']=='mirror'
    assert report['schema']['chrome_bookmark_nodes'] and report['schema']['cache.thumbnails']
    assert not (tmp_path/'backups').exists()


def test_deleted_resource_running_fetch_does_not_leave_late_files(seeded,monkeypatch,tmp_path):
    from src.flowinone.resource_library.worker import ResourceWorker
    seed=seeded();enable_mirror(seed,monkeypatch,tmp_path)
    late=tmp_path/'content'/'text'/seed.rid/'late.txt'
    def fetch(_job):
        seed.nodes.clear();write_nodes(seed)
        assert seed.sync.sync(('bookmarks',))['bookmarks']['status']=='complete'
        late.parent.mkdir(parents=True,exist_ok=True);late.write_text('late fetch')
    worker=ResourceWorker(seed.db)
    monkeypatch.setattr(worker.enrichment,'process_job',fetch)
    worker._process({'id':'deleted-job','job_type':'fetch_metadata','resource_id':seed.rid})
    assert not late.exists()


def test_later_independent_json_import_is_not_retired_as_legacy_chrome(seeded,monkeypatch,tmp_path):
    from src.flowinone.resource_library.importers import BookmarkRecord
    seed=seeded();enable_mirror(seed,monkeypatch,tmp_path)
    assert seed.sync.sync(('bookmarks',))['bookmarks']['status']=='complete'
    seed.service.import_records([BookmarkRecord(url='https://example.com/old',title='Independent export',source_key='file:other.json')],enqueue=False)
    seed.nodes.clear();write_nodes(seed)
    assert seed.sync.sync(('bookmarks',))['bookmarks']['status']=='complete'
    with seed.db.engine.connect() as conn:
        assert conn.execute(text('SELECT id FROM resources')).scalar()==seed.rid
        assert conn.execute(text('SELECT source_key FROM resource_origins')).scalar()=='file:other.json'


def test_mirror_sqlite_deletion_reclaims_disk_pages(seeded,monkeypatch,tmp_path):
    from pathlib import Path
    from src.flowinone.bookmarks.mirror import configure_mirror_storage,reclaim_mirror_storage
    seed=seeded();store=enable_mirror(seed,monkeypatch,tmp_path)
    configure_mirror_storage(seed.db.path,Path(store.db_path))
    with sqlite3.connect(seed.db.path) as conn:
        assert conn.execute('PRAGMA auto_vacuum').fetchone()[0]==2
        conn.execute('CREATE TABLE vacuum_probe(data BLOB)')
        conn.executemany('INSERT INTO vacuum_probe VALUES(?)',[(b'x'*8192,)]*256)
        conn.commit();conn.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        size=seed.db.path.stat().st_size
        conn.execute('DELETE FROM vacuum_probe');conn.commit()
    result=reclaim_mirror_storage(seed.db.path,Path(store.db_path))
    assert result[seed.db.path.name]['incremental_vacuum']
    assert seed.db.path.stat().st_size<size//2


def test_new_chrome_source_revives_a_previously_deleted_catalog_projection(seeded,monkeypatch,tmp_path):
    seed=seeded(('https://example.com/keep','https://example.com/revive'),selected={0})
    enable_mirror(seed,monkeypatch,tmp_path)
    with seed.db.write_transaction() as conn:
        conn.execute(text('UPDATE catalog_items SET is_deleted=1 WHERE id!=:id'),{'id':seed.cid})
    assert seed.sync.sync(('bookmarks',))['bookmarks']['status']=='complete'
    with seed.db.engine.connect() as conn:
        assert conn.execute(text('SELECT sum(is_deleted) FROM catalog_items')).scalar()==0
        assert conn.execute(text("SELECT count(*) FROM bookmark_bindings WHERE status='matched'")).scalar()==2


def test_mirror_bulk_fts_refresh_preserves_content_with_rowid_lookups(seeded, monkeypatch, tmp_path):
    from sqlalchemy import event

    seed = seeded(tuple(f'https://example.com/document-{i}' for i in range(12)))
    enable_mirror(seed, monkeypatch, tmp_path)
    assert seed.sync.sync(('bookmarks',))['bookmarks']['status'] == 'complete'
    with seed.db.write_transaction() as conn:
        # A large unrelated catalog must stay out of the per-bookmark lookups.
        conn.exec_driver_sql(
            'INSERT INTO catalog_fts(catalog_item_id,title,extracted_text) VALUES(?,?,?)',
            [(f'unrelated-{i}', f'Unrelated {i}', 'unrelated content') for i in range(20_000)],
        )
        conn.execute(text('UPDATE catalog_fts SET extracted_text=:body WHERE catalog_item_id=:id'),
                     {'body': 'Retained article text', 'id': seed.cid})
        conn.execute(text('UPDATE resource_fts SET extracted_text=:body WHERE resource_id=:id'),
                     {'body': 'Retained resource text', 'id': seed.rid})
    seed.nodes[0]['name'] = 'Renamed searchable document'
    write_nodes(seed)
    statements = []

    def capture(_conn, _cursor, statement, _parameters, _context, _many):
        statements.append(' '.join(statement.split()))

    event.listen(seed.db.engine, 'before_cursor_execute', capture)
    try:
        assert seed.sync.sync(('bookmarks',))['bookmarks']['status'] == 'complete'
    finally:
        event.remove(seed.db.engine, 'before_cursor_execute', capture)
    catalog_reads = [sql for sql in statements if sql.startswith('SELECT') and 'catalog_fts' in sql]
    assert len(catalog_reads) == 1
    assert all('doc.rowid = ref.fts_rowid' in sql for sql in catalog_reads)
    assert not any(sql.startswith('SELECT rowid,resource_id,title FROM resource_fts') for sql in statements)
    assert not any('FROM catalog_fts WHERE catalog_item_id=' in sql for sql in statements)
    resource_updates = [sql for sql in statements if sql.startswith('UPDATE resource_fts SET')]
    assert len(resource_updates) == 1
    assert 'WHERE rowid = (' in resource_updates[0] and 'FROM resource_fts_rowids' in resource_updates[0]
    with seed.db.engine.connect() as conn:
        assert conn.execute(text("SELECT catalog_item_id FROM catalog_fts WHERE catalog_fts MATCH 'Renamed'")).scalar_one() == seed.cid
        assert conn.execute(text("SELECT resource_id FROM resource_fts WHERE resource_fts MATCH 'Renamed'")).scalar_one() == seed.rid
        assert conn.execute(text('SELECT extracted_text FROM catalog_fts WHERE catalog_item_id=:id'), {'id':seed.cid}).scalar_one() == 'Retained article text'
        assert conn.execute(text('SELECT extracted_text FROM resource_fts WHERE resource_id=:id'), {'id':seed.rid}).scalar_one() == 'Retained resource text'
        assert conn.execute(text('SELECT count(*) FROM catalog_fts')).scalar_one() == 20_012
        assert conn.execute(text('SELECT favorite FROM item_user_state WHERE catalog_item_id=:id'), {'id':seed.cid}).scalar_one() == 1


def test_mirror_cache_lookups_do_not_hold_the_library_writer(seeded, monkeypatch, tmp_path):
    from src.flowinone.bookmarks.mirror import maintain_mirror_cache

    seed = seeded()
    store = enable_mirror(seed, monkeypatch, tmp_path)
    assert seed.sync.sync(('bookmarks',))['bookmarks']['status'] == 'complete'
    route = store.thumbnail_route
    probes = []

    def lookup(media_id):
        # Model a slow/cache-locked lookup: an independent library writer must
        # remain free while we access the other database.
        with sqlite3.connect(seed.db.path, timeout=0) as other:
            other.execute("UPDATE runtime_state SET heartbeat_at=heartbeat_at")
        probes.append(media_id)
        return route(media_id)

    monkeypatch.setattr(store, 'thumbnail_route', lookup)
    maintain_mirror_cache(seed.db, store)
    assert probes


def test_mirror_source_change_rolls_back_bulk_fts_updates_and_deletions(seeded, monkeypatch, tmp_path):
    from src.flowinone.bookmarks import backfill

    seed = seeded(('https://example.com/first', 'https://example.com/second'))
    enable_mirror(seed, monkeypatch, tmp_path)
    assert seed.sync.sync(('bookmarks',))['bookmarks']['status'] == 'complete'
    with seed.db.engine.connect() as conn:
        before = conn.execute(text('SELECT title,description,tags,extracted_text FROM catalog_fts WHERE catalog_item_id=:id'), {'id':seed.cid}).one()
    seed.nodes[0]['name'] = 'Replacement title'
    seed.nodes.pop()
    write_nodes(seed)
    with monkeypatch.context() as changed:
        changed.setattr(backfill, 'bookmark_file_sha', lambda _path: 'changed-during-sync')
        result = seed.sync.sync(('bookmarks',))['bookmarks']
    assert result['status'] == 'failed'
    assert 'snapshot changed' in result['error']
    with seed.db.engine.connect() as conn:
        assert conn.execute(text('SELECT count(*) FROM bookmark_bindings')).scalar_one() == 2
        assert conn.execute(text('SELECT count(*) FROM resources')).scalar_one() == 2
        assert conn.execute(text('SELECT title,description,tags,extracted_text FROM catalog_fts WHERE catalog_item_id=:id'), {'id':seed.cid}).one() == before
    # A fresh transaction must load fresh rowids after the rollback.
    assert seed.sync.sync(('bookmarks',))['bookmarks']['status'] == 'complete'
    with seed.db.engine.connect() as conn:
        assert conn.execute(text('SELECT count(*) FROM bookmark_bindings')).scalar_one() == 1
        assert conn.execute(text('SELECT title FROM catalog_fts WHERE catalog_item_id=:id'), {'id':seed.cid}).scalar_one() == 'Replacement title'
