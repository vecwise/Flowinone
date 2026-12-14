"""Local refresh keeps scan/projection ordering and works through public entries."""
from pathlib import Path

import pytest
from PIL import Image
from bs4 import BeautifulSoup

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
    found = CatalogService(db).list(CatalogQuery.create(sources=['local'], q='new'))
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
