"""Shared source navigation uses indexed identities and preserves source boundaries."""
from urllib.parse import parse_qs, urlsplit

import pytest
from bs4 import BeautifulSoup

from run import create_app
from src.flowinone.catalog.browse import CatalogService
from src.flowinone.catalog.query import CatalogQuery
from src.flowinone.catalog.sync import CatalogSyncService
from src.flowinone.catalog.targets import BrowseTarget, BrowseTargetService
from src.flowinone.catalog.workbench import source_folder_trees
from src.flowinone.resource_library.database import get_resource_database
from src.flowinone.web.browse_sources import source_return_url


@pytest.fixture
def navigation(tmp_path, monkeypatch, automatic_eagle, automatic_local):
    external, internal = tmp_path/'external', tmp_path/'internal'
    for base in (external, internal):
        (base/'Design'/'Child').mkdir(parents=True)
    (external/'Unindexed'/'Deep').mkdir(parents=True)
    outside=tmp_path/'outside';outside.mkdir()
    (external/'escape').symlink_to(outside,target_is_directory=True)
    monkeypatch.setattr('src.flowinone.config.DB_route_external',str(external))
    monkeypatch.setattr('src.flowinone.config.DB_route_internal',str(internal))
    library='a'*64
    folders={'parent':{'name':'Eagle Parent','parent_id':None},
             'child':{'name':'Child','parent_id':'parent'},'empty':{'name':'Empty','parent_id':None}}
    monkeypatch.setattr(BrowseTargetService,'eagle_library',lambda self:library)
    monkeypatch.setattr('src.flowinone.catalog.folders.get_eagle_catalog_folders',lambda **kwargs:(library,folders))
    monkeypatch.setattr('src.flowinone.catalog.blueprint.is_eagle_available',lambda:True)
    monkeypatch.setattr('src.flowinone.web.common.compute_feature_flags',lambda **kwargs:{'eagle':True,'chrome':True,'youtube':True,'db':True})
    monkeypatch.setattr('src.flowinone.catalog.presentation.resolve_bookmark_ids',lambda *args:[])
    app=create_app({'TESTING':True,'FLOWINONE_RESOURCE_DB_PATH':str(tmp_path/'nav.db'),
                    'FLOWINONE_RESOURCE_LINK_THUMBNAILS':False,'FLOWINONE_CATALOG_SYNC_INLINE':False})
    db=get_resource_database(tmp_path/'nav.db');sync=CatalogSyncService(db);ids={}
    with db.write_transaction() as conn:
        for name,source,path,metadata,detail in [
            ('external','local','Design/Child/a.jpg',{},'/image/Design/Child/a.jpg?src=external'),
            ('internal','local','Design/Child/a.jpg',{},'/image/Design/Child/a.jpg?src=internal'),
            ('eagle','eagle','',{'folders':['parent','child']},'/EAGLE_image/eagle/'),
            ('book','bookmarks','',{'folder_path':'Bookmarks Bar / Design'},'https://example.com/book')]:
            ids[name]=sync._upsert(conn,identity_key=f'nav:{name}',source_kind=source,source_key=name,
                source_path=path,item_type='image' if source!='bookmarks' else 'web_page',title=name,
                detail_uri=detail,metadata=metadata,original_url=detail if source=='bookmarks' else '')
    for name in ('external','eagle','book'):
        CatalogService(db).record_event(ids[name],'favorite')
    monkeypatch.setattr('src.flowinone.web.eagle.get_eagle_folders',lambda:({'name':'Eagle'},[]))
    monkeypatch.setattr('src.flowinone.web.chrome.get_chrome_bookmarks',lambda *args:({'name':'Chrome'},[]))
    monkeypatch.setattr('src.flowinone.web.local.get_all_folders_info',lambda *args:({'name':'Local'},[]))
    return app,db,ids,library,external


def test_all_galleries_share_ordered_selected_source_blocks_and_folder_range_links(navigation):
    app,db,ids,library,_=navigation; client=app.test_client()
    for path in ['/navigator/','/EAGLE_folders/','/chrome/bookmark_bar/','/folders/']:
        response=client.get(path+'?ui=workbench&favorite=1')
        assert response.status_code==200
        page=BeautifulSoup(response.data,'html.parser')
        assert [node['data-folder-section'] for node in page.select('[data-folder-section]')]==['bookmarks','eagle','local']
        expected = ['1', 'auto', '2', '4', '5', '6', '7'] if path == '/navigator/' else ['1', '2', '4', '5', '7']
        assert [b['data-gallery-columns-option'] for b in page.select('[data-gallery-columns-option]')] == expected
        parent=page.select_one(f'[data-folder-key="eagle_tree:{library}:parent"]')
        assert parent.select_one('small').text=='1'  # Duplicate parent/child membership counts once.
        link = urlsplit(parent.select_one('a')['href'])
        values = parse_qs(link.query)
        if path == '/EAGLE_folders/':
            assert link.path == '/EAGLE_folder/parent/' and 'mode' not in values
        else:
            assert values['favorite']==['1']
            assert values['target']==[f'eagle_tree:{library}:parent']
    page=BeautifulSoup(client.get('/EAGLE_folders/?ui=workbench&source=bookmarks&source=local').data,'html.parser')
    assert [n['data-folder-section'] for n in page.select('[data-folder-section]')]==['bookmarks','local']


def test_large_gallery_loads_folders_and_statistics_separately(navigation, monkeypatch):
    app, _, _, library, _ = navigation
    monkeypatch.setattr(CatalogService, 'has_large_inventory', lambda self: True)
    client = app.test_client()
    path = '/navigator/?favorite=1&ui=workbench'
    with monkeypatch.context() as patch:
        def unexpected(*args, **kwargs):
            pytest.fail('The first page should defer the full folder tree and facets')
        patch.setattr('src.flowinone.catalog.workbench.source_folder_trees', unexpected)
        patch.setattr(CatalogService, 'facets', unexpected)
        page = BeautifulSoup(client.get(path).data, 'html.parser')
    assert page.select_one('[data-load-fragment="navigator-stats"]')
    assert len(page.select('.gallery-card')) == 3
    assert not page.select('[data-folder-key]')
    stats = client.get(path, headers={'X-Flowinone-Fragment': 'navigator-stats'})
    assert '3 個項目' in stats.get_data(as_text=True)
    folder = client.get(path, headers={'X-Flowinone-Fragment': 'sidebar-eagle'})
    tree = BeautifulSoup(folder.data, 'html.parser')
    assert [section['data-folder-section'] for section in tree.select('[data-folder-section]')] == ['eagle']
    assert tree.select_one(f'[data-folder-key="eagle_tree:{library}:parent"] small').text == '1'
    counts = client.get(path, headers={'X-Flowinone-Fragment': 'sidebar-counts'})
    assert counts.json['favorites'] == 3
    assert client.get('/navigator/?source=local', headers={'X-Flowinone-Fragment': 'sidebar-eagle'}).status_code == 404


def test_subtree_queries_preserve_favorites_and_disambiguate_local_roots(navigation, monkeypatch):
    app,db,ids,library,_=navigation;service=CatalogService(db)
    def matches(target,**filters):
        return {item['id'] for item in service.list(CatalogQuery.create(target=target,**filters))['items']}
    assert matches(f'eagle_tree:{library}:parent',favorite=True)=={ids['eagle']}
    assert matches('local_folder:external:Design',favorite=True)=={ids['external']}
    assert matches('local_folder:internal:Design',favorite=True)==set()
    assert matches('local_folder:internal:Design')=={ids['internal']}
    assert matches('local_folder:external:Design',sources=['bookmarks'])==set()
    local,eagle,_=source_folder_trees(db,CatalogQuery.create(favorite=True),eagle_allowed=True)
    assert {n['name']:n['count'] for n in eagle}=={'Eagle Parent':1,'Empty':0}
    monkeypatch.setattr('src.flowinone.config.DB_route_internal',str(navigation[4]))
    local,_,_=source_folder_trees(db,CatalogQuery.create(),eagle_allowed=False)
    assert {n['name']:n['count'] for n in local}=={'external（外部）':1,'external（內部）':1}


def test_local_lazy_children_include_unindexed_directories_and_reject_escape(navigation):
    app,db,ids,library,_=navigation;client=app.test_client()
    response=client.get('/api/workbench/local-folders?root=external&favorite=1&folder=old')
    assert response.status_code==200
    nodes={node['name']:node for node in response.json['nodes']}
    assert set(nodes)=={'Design','Unindexed'}
    assert nodes['Unindexed']['count']==0
    values=parse_qs(urlsplit(nodes['Design']['url']).query)
    assert values['favorite']==['1'] and 'folder' not in values
    assert values['target']==['local_folder:external:Design']
    for path in ['../outside','/etc','escape']:
        assert client.get('/api/workbench/local-folders',query_string={'root':'external','path':path}).status_code in {400,404}
    assert client.get('/api/workbench/local-folders?root=external&source=bookmarks').status_code==403


def test_source_removal_clears_invalid_folder_only_and_keeps_range(navigation):
    app,_,_,library,_=navigation
    with app.test_request_context('/navigator/?ui=workbench'):
        value=source_return_url(f'/navigator/?target=eagle_tree:{library}:parent&favorite=1&unviewed=1&ui=workbench',('local',))
        values=parse_qs(urlsplit(value).query)
        assert 'target' not in values and values['favorite']==values['unviewed']==['1']
        assert values['folder_reset']==['1']
    for value in ['local_folder:external:../secret','local_folder:bad:Design','local_folder:external:/etc']:
        with pytest.raises(ValueError):BrowseTarget.parse(value)
