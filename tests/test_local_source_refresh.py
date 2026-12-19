"""Local refresh keeps scan/projection ordering and works through public entries."""
from pathlib import Path

import pytest
from PIL import Image
from bs4 import BeautifulSoup
from sqlalchemy import text

from run import create_app
from src.file_handler import item_db
from src.flowinone.catalog.browse import CatalogService
from src.flowinone.catalog.query import CatalogQuery
from src.flowinone.catalog.sync import CatalogSyncService
from src.flowinone.resource_library.database import get_resource_database


@pytest.fixture
def local_source(tmp_path, monkeypatch):
    root = tmp_path / 'media'
    root.mkdir()
    Image.new('RGB', (20, 20), 'red').save(root / 'new.png')
    monkeypatch.setattr(item_db, 'ITEM_DB_PATH', str(tmp_path / 'items.db'))
    monkeypatch.setattr(item_db, 'DB_route_external', str(root))
    monkeypatch.setattr('src.flowinone.config.DB_route_external', str(root))
    monkeypatch.setattr('src.flowinone.config.DB_route_internal', str(root))
    monkeypatch.setattr('src.flowinone.web.local.DB_route_external', str(root))
    monkeypatch.setattr('src.flowinone.web.common.compute_feature_flags',
                        lambda: {'db': True, 'chrome': False, 'youtube': False, 'eagle': False})
    app = create_app({'TESTING': True, 'FLOWINONE_RESOURCE_DB_PATH': str(tmp_path / 'catalog.db'),
                      'FLOWINONE_RESOURCE_LINK_THUMBNAILS': False})
    db = get_resource_database(Path(app.config['FLOWINONE_RESOURCE_DB_PATH']))
    return app, db, root


@pytest.mark.parametrize('entry', ['web', 'cli', 'api', 'inline-api'])
def test_refresh_scans_then_makes_new_files_searchable(local_source, entry):
    app, db, root = local_source
    app.config['FLOWINONE_CATALOG_SYNC_INLINE'] = entry == 'inline-api'
    if entry == 'cli':
        result = app.test_cli_runner().invoke(args=['catalog-sync', '--source', 'local', '--refresh-local-index'])
        assert result.exit_code == 0, result.output
    else:
        client = app.test_client()
        page = BeautifulSoup(client.get('/library/sources/').data, 'html.parser')
        token = page.select_one('input[name="csrf_token"]')['value']
        if entry == 'web':
            response = client.post('/update_db?format=json', data={'csrf_token': token})
            assert response.status_code == 200
            assert response.json['inserted'] == 1
            assert response.json['catalog']['status'] == 'complete'
        else:
            response = client.post('/api/catalog/sync', json={'sources': ['local'], 'refresh_local_index': True},
                                   headers={'X-CSRF-Token': token})
            if entry == 'inline-api':
                assert response.status_code == 200
                assert response.json['local']['status'] == 'complete'
            else:
                assert response.status_code == 202
                assert response.json['job']['payload']['refresh_local_index'] is True
                from src.flowinone.resource_library.worker import ResourceWorker
                assert ResourceWorker(db, max_workers=1).run_until_idle(max_jobs=1) == 1
    assert not CatalogService(db).list(CatalogQuery.create(mode="general", sources=["local"], q="new"))["items"]
    found = CatalogService(db).list(CatalogQuery.create(mode='nsfw', sources=['local'], q='new'))
    assert [item['title'] for item in found['items']] == ['new.png']


def test_failed_scan_never_projects_partial_index(local_source, monkeypatch):
    _, db, _ = local_source
    monkeypatch.setattr(item_db, 'update_item_database', lambda: {'seen': 1, 'errors': [('bad.png', 'read error')]})
    def unexpected(*args, **kwargs):
        pytest.fail('partial index must not be projected')
    monkeypatch.setattr(CatalogSyncService, 'sync', unexpected)
    result = CatalogSyncService(db).refresh_sources(['local'], refresh_local_index=True)
    assert result['local']['status'] == 'failed'
    assert result['local']['index']['seen'] == 1
    assert result['local']['error'] == 'read error'


def test_incremental_directory_rename_and_removal_only_walk_affected_subtree(local_source, monkeypatch):
    _, db, root = local_source
    original = root / "#old"
    sibling = root / "#old-ish"
    for directory, name in ((original, "photo.jpg"), (sibling, "sibling.jpg")):
        (directory / "#nested").mkdir(parents=True)
        (directory / "#nested" / name).touch()
    service = CatalogSyncService(db)
    service.refresh_sources(["local"], refresh_local_index=True)
    renamed = original.rename(root / "#moved")
    walked = []
    original_walk = item_db.iter_tagged_items

    def scoped_walk(base, *, subtree=None):
        assert subtree is not None
        walked.append(Path(subtree))
        yield from original_walk(base, subtree=subtree)

    monkeypatch.setattr(item_db, "iter_tagged_items", scoped_walk)

    def sync(paths):
        return service.refresh_sources(
            ["local"], refresh_local_index=True, local_delta={"root": str(root), "paths": paths},
        )["local"]

    renamed_result = sync({"#old": True, "#moved": True, "#moved/#nested/photo.jpg": False})
    assert renamed_result["status"] == "complete"
    assert renamed_result["index"]["inserted"] == renamed_result["index"]["removed"] == 1
    assert walked == [renamed]
    with db.engine.connect() as conn:
        paths = list(conn.execute(text("""
            SELECT source_path FROM catalog_origins WHERE source_kind='local' AND stale=0 ORDER BY source_path
        """)).scalars())
    assert paths == ["#moved/#nested/photo.jpg", "#old-ish/#nested/sibling.jpg", "new.png"]
    (renamed / "#nested" / "photo.jpg").unlink()
    (renamed / "#nested").rmdir()
    renamed.rmdir()
    assert sync({"#moved": True})["index"]["removed"] == 1
    assert walked == [renamed]
    assert [item["title"] for item in CatalogService(db).list(
        CatalogQuery.create(mode='nsfw', sources=["local"], q="photo")
    )["items"]] == []


def test_incremental_deletion_can_retry_after_item_index_committed(local_source, monkeypatch):
    _, db, root = local_source
    service = CatalogSyncService(db)
    service.refresh_sources(["local"], refresh_local_index=True)
    (root / "new.png").unlink()
    arguments = {"refresh_local_index": True, "local_delta": {"root": str(root), "paths": {"new.png": False}}}
    project = service._sync_local_rows

    def transient_failure(*_args):
        raise RuntimeError("Catalog transaction failed")

    monkeypatch.setattr(service, "_sync_local_rows", transient_failure)
    assert service.refresh_sources(["local"], **arguments)["local"]["status"] == "failed"
    assert item_db.fetch_items()["items"] == []
    monkeypatch.setattr(service, "_sync_local_rows", project)
    result = service.refresh_sources(["local"], **arguments)["local"]
    assert result["status"] == "complete" and result["count"] == 0
    assert not CatalogService(db).list(CatalogQuery.create(mode='nsfw', sources=["local"], q="new"))["items"]


def test_incremental_case_only_rename_retires_old_spelling(local_source):
    _, db, root = local_source
    service = CatalogSyncService(db)
    service.refresh_sources(["local"], refresh_local_index=True)
    (root / "new.png").rename(root / "New.png")
    delta = {"root": str(root), "paths": {"new.png": False, "New.png": False}}
    assert service.refresh_sources(
        ["local"], refresh_local_index=True, local_delta=delta,
    )["local"]["status"] == "complete"
    assert [row["relative_path"] for row in item_db.fetch_items()["items"]] == ["New.png"]
    with db.engine.connect() as conn:
        paths = conn.execute(text("SELECT source_path FROM catalog_origins WHERE source_kind='local' AND stale=0")).scalars().all()
    assert paths == ["New.png"]
