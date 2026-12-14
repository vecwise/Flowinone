"""CSRF-protected home organization using existing local management surfaces."""
from flask import abort, flash, redirect, render_template, request, url_for
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from .http import bp, _database
from .collections import get_collection
from .home_preferences import HomePreferenceService
from .home_discovery import HomeDiscoveryService
from .modes import MODE_LABELS, normalize_mode
from .presentation import visible_items
from .query import CatalogQuery
from src.flowinone.web.browse_modes import current_mode
from src.flowinone.web.browse_sources import current_sources, explicit_sources
from src.flowinone.web.ui_variants import is_ui_url


def _collection(key):
    try:
        return get_collection(key,_database())
    except (ValueError,LookupError):
        abort(404,description='這個主題目前無法使用；請返回首頁調整來源或選擇其他集合。')


@bp.get('/library/collections/home/')
def home_collection_settings():
    try:
        mode=normalize_mode(request.args.get('mode') or current_mode())
    except ValueError as exc:
        abort(400,description=str(exc))
    return render_template('manage.html',management='home-collections',title='首頁集合整理 · '+MODE_LABELS[mode],
        home_preferences=HomePreferenceService(_database()).list(mode),organize_mode=mode,mode_labels=MODE_LABELS)


@bp.route('/library/collections/<key>/home/',methods=['GET','POST'])
def home_collection_options(key):
    collection=_collection(key)
    preferences=HomePreferenceService(_database())
    error=None
    if request.method=='POST':
        try:
            action=request.form.get('action','')
            if action=='save':
                saved=preferences.save_candidate(key,label=request.form.get('save_label'))
                flash('已保存為智慧集合，可以繼續調整名稱與收錄條件。','collection')
                return redirect(url_for('catalog.collection_editor',key=saved.key),code=303)
            preferences.update(key,action,sources=current_sources(),cover_item_id=request.form.get('cover_item_id',''),
                order=request.form.get('sort_order','0'),pinned='pinned' in request.form,hidden='hidden' in request.form)
        except (ValueError,LookupError) as exc:
            error=str(exc)
        else:
            flash('首頁集合設定已更新；原始作品仍保留。','collection')
            target=request.form.get('return_to','')
            if not is_ui_url(target):
                target=url_for('catalog.home_collection_options',key=key,source=explicit_sources())
            if urlsplit(target).path.startswith('/home/'):
                parsed=urlsplit(target)
                pairs=[(k,v) for k,v in parse_qsl(parsed.query) if k!='home_resume']
                target=urlunsplit(('', '', parsed.path,urlencode([*pairs,('home_resume','1')]),''))
            return redirect(target,code=303)
    prefs=preferences.list(collection.mode)
    pref=next((row for row in prefs if row['entry_key']==key or row['saved_collection_key']==key),{})
    if error and request.form.get('action')=='settings':
        pref={**pref,'pinned':'pinned' in request.form,'hidden':'hidden' in request.form,
              'sort_order':request.form.get('sort_order','0'),'cover_item_id':request.form.get('cover_item_id','')}
    home=HomeDiscoveryService(_database())
    active=tuple(source for source in current_sources() if source!='eagle' or home.catalog._eagle_allowed())
    query=CatalogQuery.create(mode=collection.mode,sources=active,presentation='works',
        target='collection:'+key,media=collection.default_media,
        archive=(collection.rules or {}).get('filters',{}).get('archive'),
        q=request.args.get('q',''),cursor=request.args.get('cursor',''),limit=24)
    payload=home.catalog.list(query,include_facets=False) if active else {'items':[],'next_cursor':None,'total_estimate':0}
    choices=visible_items(home.catalog,payload,query) if active else []
    return render_template('manage.html',management='home-collection-options',title='整理集合 · '+collection.label,
        organizing_collection=collection,home_preference=pref,home_preference_error=error,
        cover_choices=choices,cover_next=payload['next_cursor'],cover_query=query,mode_labels=MODE_LABELS,
        organize_eagle_allowed=home.catalog._eagle_allowed()),400 if error else 200
