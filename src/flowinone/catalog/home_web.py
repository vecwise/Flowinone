"""Home and paged Collection directory over the shared discovery service."""
from contextlib import nullcontext

from flask import abort, make_response, render_template, request, url_for
from .home_cache import has, on_demand
from .http import bp, _database
from .home_discovery import HomeDiscoveryService, TYPE_OPTIONS
from .modes import MODE_LABELS
from .home_modes import HOME_MODES
from .reading_web import continuing_works
from src.flowinone.web.browse_modes import current_mode, mode_preference, remember_mode
from src.flowinone.web.browse_sources import current_sources


def _integer(name, default=0):
    try:
        return max(default, min(100000,int(request.args.get(name,default))))
    except ValueError:
        abort(400,description='頁次與推薦批次需要整數。')


def render_home(mode=None, *, directory=False):
    if mode is not None and mode not in MODE_LABELS:
        abort(404,description='不支援的瀏覽模式。')
    explicit = mode is not None
    mode = mode or current_mode()
    service = HomeDiscoveryService(_database())
    sources = current_sources()
    from .blueprint import is_eagle_available
    eagle_available = 'eagle' not in sources or (is_eagle_available() and service.catalog._eagle_allowed())
    active = tuple(s for s in sources if s!='eagle' or eagle_available)
    term, kind = request.args.get('q','').strip()[:300],request.args.get('kind','')
    if kind not in dict(TYPE_OPTIONS):
        abort(400,description='不支援的集合類型。')
    discovery_limit = None if directory or term or kind else 24
    fragment = request.headers.get('X-Flowinone-Fragment') == 'home-shelves'
    large = bool(active) and service.catalog.has_large_inventory()
    home_deferred = large and not fragment and request.args.get('shelves') != '1' and not has(
        service.database, 'entries', service.entries_context(mode, active, discovery_limit),
    )
    if home_deferred:
        entries = []
    elif large:
        entries = service.prepare_entries(mode, active, discovery_limit)
    else:
        with on_demand() if discovery_limit is not None else nullcontext():
            entries = service.entries(mode, active, discovery_limit=discovery_limit)
    from .aliases import AliasService
    aliases=AliasService(_database()).mapping()
    search_terms={term.casefold(),*(aliases.canonical(key,term).casefold() for key in ('tag','people'))}
    batch, page = _integer('batch'),_integer('page',1)
    filtered = [entry for entry in entries if (not kind or entry['content_kind']==kind)
                and (not term or any(value in (entry['label']+' '+entry['reason']).casefold() for value in search_terms))]
    listing = directory or bool(term or kind)
    shelves = service.shelves(entries,batch=batch)
    pages = max(1,(len(filtered)+23)//24)
    page = min(page,pages)
    shown = filtered[(page-1)*24:page*24]
    displayed = shown if listing else list({e['key']:e for key in ('featured','topics','saved') for e in shelves[key]}.values())
    covers = service.covers(displayed,active)

    def home_url(**changes):
        values = {'mode':mode,'q':term or None,'kind':kind or None,'batch':batch or None,**changes}
        return url_for('catalog.collection_directory' if directory else 'catalog.collection_home',**values)

    template = 'components/_home_shelves_fragment.html' if fragment else 'collection_home.html'
    response = make_response(render_template(template,title=f'{MODE_LABELS[mode]} · Flowinone',
        continuing_works=continuing_works(mode,active) if active and not home_deferred else [],
        mode=mode,mode_label=MODE_LABELS[mode],collections=entries,shelves=shelves,cover_map=covers,
        listing=listing,directory=directory,shown=shown,filtered_count=len(filtered),term=term,kind=kind,
        type_options=TYPE_OPTIONS,home_url=home_url,page=page,pages=pages,batch=batch,
        eagle_available=eagle_available,home_scope=mode+':'+','.join(sources),home_mode=HOME_MODES[mode],
        home_deferred=home_deferred))
    return remember_mode(response,mode) if explicit or not mode_preference() else response


@bp.get('/home/<mode>/collections/')
@bp.get('/home/collections/')
def collection_directory(mode=None):
    return render_home(mode,directory=True)
