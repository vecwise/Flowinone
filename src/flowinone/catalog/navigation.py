"""Persistent Navigator shortcuts. Links expand defaults into independent, shareable queries."""
import json
from uuid import uuid4

from flask import flash, g, redirect, render_template, request, url_for
from sqlalchemy import text

from src.flowinone.identifiers import utc_now_text
from src.flowinone.web.browse_sources import SOURCE_OPTIONS
from .http import bp, _database
from .media import MEDIA_LABELS
from .modes import ModeService
from .query import CATALOG_SOURCES

SORTS = {'daily':'每日探索', 'recently_added':'最近加入', 'recently_viewed':'最近瀏覽', 'most_viewed':'我的開啟次數',
         'title':'標題', 'random':'純隨機', 'personalized':'符合偏好', 'website_views':'原站觀看次數',
         'favorites':'最愛優先'}
VIEWS = {'grid':'網格', 'masonry':'瀑布流', 'list':'列表'}
COLUMNS = ('auto','2','4','5','6','7')
FLAGS = ('show_sources','show_mode','show_sort','favorite','unviewed','reverse')


def initial(key, name, **overrides):
    return dict({'key':key, 'name':name, 'media':'', 'sources':list(CATALOG_SOURCES),
                 'mode':'general', 'group':'', 'target':'', 'sort':'daily', 'view':'masonry',
                 'columns':'auto', 'show_sources':True, 'show_mode':True, 'show_sort':True,
                 'favorite':False, 'unviewed':False, 'reverse':False}, **overrides)


DEFAULTS = {
    'library':initial('library','我的收藏'),
    'general':initial('general','General'),
    'music':initial('music','Music', sources=['bookmarks'], group='@music', view='grid',
                    show_sources=False, show_mode=False),
    'video':initial('video','影片', media='video', mode='nsfw', sources=['bookmarks','eagle'], view='grid', columns='5'),
    'album':initial('album','漫畫／圖集', media='album', mode='nsfw', sources=['bookmarks','eagle'], show_mode=False),
}


def load(conn):
    raw = conn.exec_driver_sql("SELECT metadata_json FROM runtime_state WHERE component='navigation_entries'").scalar()
    return json.loads(raw) if raw else list(DEFAULTS.values())


def entries():
    if 'navigation_entries' not in g:
        with _database().engine.connect() as conn:
            g.navigation_entries = load(conn)
            g.music_group = ModeService._folders(conn)['music']
    return g.navigation_entries


def current_entry():
    if request.endpoint == 'catalog.navigator_page':
        return next((row for row in entries() if row['key'] == request.args.get('entry')), None)


def destination(row):
    group = g.music_group if row['group'] == '@music' else row['group']
    media = row['media']
    return url_for('catalog.navigator_page', entry=row['key'], scope='all',
                   channel=media if media in ('video','album') else None,
                   media=media or None, mode=row['mode'], source=row['sources'],
                   bookmark_group=group or None, target=row.get('target') or None, sort=row['sort'], view=row['view'], columns=row['columns'],
                   **{flag:1 for flag in ('favorite','unviewed','reverse') if row[flag]})


def navigation_context():
    rows = entries()
    return {'nav_links': [(row['key'], row['name'], destination(row)) for row in rows],
            'nav_entry':current_entry()}


def folder_choices():
    with _database().engine.connect() as conn:
        return list(conn.exec_driver_sql("""SELECT DISTINCT json_extract(metadata_json,'$.folder_path') AS path
            FROM catalog_origins WHERE source_kind='bookmarks' AND stale=0 AND json_valid(metadata_json)
            AND path IS NOT NULL AND path<>'' ORDER BY path COLLATE NOCASE""").scalars())


def validate(row):
    if not 1 <= len(row['name']) <= 20:
        raise ValueError('請填寫 1 至 20 個字的入口名稱。')
    if not row['sources'] or set(row['sources']) - set(CATALOG_SOURCES):
        raise ValueError('至少選擇一個有效來源。')
    if row.get('target'):
        from .targets import BrowseTarget
        kind = BrowseTarget.parse(row['target']).kind
        source = {'eagle_tree':'eagle', 'local_folder':'local'}.get(kind)
        if not source or source not in row['sources'] or row['group']:
            raise ValueError('請只選一個資料夾，並勾選對應來源。')
    if row['group'] and ('bookmarks' not in row['sources'] or len(row['group']) > 500
                         or any(not part.strip() for part in row['group'].split('/'))):
        raise ValueError('限定書籤資料夾時請勾選書籤，並填寫有效路徑。')
    if (row['media'] not in MEDIA_LABELS or row['mode'] not in ('general','nsfw') or row['sort'] not in SORTS
            or row['view'] not in VIEWS or row['columns'] not in COLUMNS):
        raise ValueError('請確認類型、模式、排序與欄數。')


def update(rows):
    form = request.form
    action, key = form.get('action'), form.get('key')
    selected = next((row for row in rows if row['key']==key), None)
    if action == 'restore':
        return list(DEFAULTS.values()), None
    if action == 'order':
        keys = form.getlist('order')
        mapping = {row['key']:row for row in rows}
        if sorted(keys) != sorted(mapping):
            raise ValueError('入口已變更，請重新整理。')
        return [mapping[k] for k in keys], None
    if action == 'add':
        if len(rows) >= 20:
            raise ValueError('最多可設定 20 個入口。')
        selected = initial('custom-' + uuid4().hex[:12], '')
        rows.append(selected)
    if not selected:
        raise ValueError('找不到此入口。')
    if action == 'remove' and key not in DEFAULTS:
        rows.remove(selected)
    elif action == 'reset' and key in DEFAULTS:
        rows[rows.index(selected)] = selected = DEFAULTS[key]
    elif action in ('edit','add','capture'):
        row = selected.copy()
        for field in ('name','media','mode','sort','group','target','view','columns'):
            if field in form:
                row[field] = form[field].strip()
        row['sources'] = list(dict.fromkeys(form.getlist('source')))
        for flag in FLAGS:
            if action != 'capture' or not flag.startswith('show_'):
                row[flag] = form.get(flag) == '1'
        if action == 'capture' and selected['group'] == '@music' and row['group'] == g.music_group:
            row['group'] = '@music'
        validate(row)
        if any(r is not selected and r['name']==row['name'] for r in rows):
            raise ValueError('已有同名入口。')
        rows[rows.index(selected)] = selected = row
    else:
        raise ValueError('不支援的操作。')
    return rows, selected if action in ('capture','reset') else None


@bp.route('/library/navigation/', methods=['GET','POST'])
def navigation_settings():
    if request.method == 'POST':
        entries()
        try:
            with _database().write_transaction() as conn:
                rows, target = update(load(conn))
                conn.execute(text("""INSERT INTO runtime_state(component,heartbeat_at,metadata_json)
                    VALUES('navigation_entries',:now,:data) ON CONFLICT(component) DO UPDATE SET
                    heartbeat_at=excluded.heartbeat_at,metadata_json=excluded.metadata_json"""),
                    {'now':utc_now_text(), 'data':json.dumps(rows, ensure_ascii=False)})
        except ValueError as exc:
            if request.headers.get('X-Flowinone-Fragment') == 'navigation':
                return {'error': str(exc)}, 400
            flash(str(exc), 'nav-error')
        else:
            if request.headers.get('X-Flowinone-Fragment') == 'navigation':
                return {'message': '導覽列設定已儲存。', 'entry': target['key'] if target else '',
                        'url': destination(target) if target else ''}
            if target:
                return redirect(destination(target), code=303)
            flash('導覽列設定已儲存。', 'nav-ok')
        return redirect(url_for('catalog.navigation_settings'), code=303)
    from .smart_collections import SmartCollectionService
    choices = SmartCollectionService(_database()).folder_options()
    bookmark_paths = [key.partition(':')[2] for key, _ in choices if key.startswith('bookmarks_folder:')]
    targets = {key:label for key,label in choices if key.startswith(('eagle_tree:','local_folder:'))}
    for row in entries():
        if row.get('target'):
            targets.setdefault(row['target'], '原資料夾（未同步或已移除）')
    return render_template('manage.html', management='navigation', title='導覽列設定 · Flowinone',
                           rows=entries(), media_labels=MEDIA_LABELS, sources=dict(SOURCE_OPTIONS),
                           views=VIEWS, sorts=SORTS, columns=COLUMNS, folders=bookmark_paths, targets=targets,
                           new_entry=initial('', ''), music_group=g.music_group)
