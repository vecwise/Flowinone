"""Video detail metadata and links into a fresh video search."""

from dataclasses import replace
import re
from urllib.parse import urlencode

from flask import abort, flash, redirect, request, url_for
from sqlalchemy import text

from src.allinone_core.providers import PROFILE
from src.flowinone.web.browse_channels import VIDEO_WATCH_ENDPOINTS

from .classification import EAGLE_REFRESH_NOTE_PREFIX
from .http import bp, _database
from .query import CatalogQuery
from .query_params import query_pairs
from .video_cast import VideoCastService


def _watch_url(endpoint, item_id, *, editor=False, search=""):
    args = [(key, value) for key, value in request.args.items(multi=True)
            if key not in {"edit_cast", "cast_search"}]
    if editor:
        args.append(("edit_cast", "1"))
    if search:
        args.append(("cast_search", search))
    path = url_for(endpoint, item_id=item_id)
    return path + ("?" + urlencode(args) if args else "")


@bp.post("/watch/<item_id>/cast/")
def edit_video_cast(item_id):
    from src.flowinone.web.browse_modes import current_mode
    from src.flowinone.web.detail_recommendations import detail_query
    from .artifacts import PersonService
    from .browse import CatalogService

    database = _database()
    query = detail_query()
    scope = CatalogQuery.create(channel="video", mode=current_mode(), sources=query.sources, archive=query.archive)
    if not CatalogService(database).matching_ids(scope, [item_id]):
        abort(404)
    action = request.form.get("action", "")
    person = request.form.get("person_id", "")
    name = request.form.get("name", "")
    search = request.args.get("cast_search", "")[:200]
    service = VideoCastService(database)
    try:
        if action == "rename":
            if person not in {actor["id"] for actor in service.for_item(item_id)}:
                raise ValueError("請選擇這部影片的演員。")
            PersonService(database).rename(person, name)
        else:
            service.edit(item_id, action, person_id=person, name=name)
    except LookupError:
        abort(404)
    except ValueError as exc:
        flash(str(exc), "video-cast-error")
    else:
        flash("已將演員資料儲存到 Flowinone。", "video-cast")
    return redirect(_watch_url("catalog.video_watch", item_id, editor=True, search=search) + "#video-cast", 303)


def video_metadata_context(catalog, item, query, targets):
    scope = CatalogQuery.create(channel='video', mode=query.mode, sources=query.sources, archive=query.archive)
    item_id = item['id']

    def search_url(target):
        return url_for('catalog.navigator_page') + '?' + urlencode(query_pairs(target))

    cast_service = VideoCastService(catalog.database)
    cast = cast_service.for_item(item_id)
    for actor in cast:
        actor["url"] = search_url(replace(scope, target=f'performer:{actor["id"]}'))
    editing = request.endpoint in VIDEO_WATCH_ENDPOINTS and request.args.get("edit_cast") == "1"
    cast_search = request.args.get("cast_search", "").strip()[:200] if editing else ""
    confirmed_names = {actor["name"].casefold() for actor in cast}
    groups = {}
    for entry in targets:
        if entry['kind'] != 'person':
            groups.setdefault(entry['kind'], {})[entry['label']] = search_url(replace(scope, target=entry['target']))
    fields = item['classification']['fields']
    account = fields.get('uploader_account', {})
    account_values = account.get('values', ())
    uploader = None
    visible_fields = set()
    if PROFILE.get('account_host') and len(account_values) == 1 and not account['conflict']:
        match = re.fullmatch(re.escape(PROFILE['account_host']) + r':id:([0-9]+)', account_values[0])
        if match:
            names = fields.get('uploader_name', {}).get('values', ())
            name = names[0] if len(names) == 1 else None
            uploader = {
                'name': name,
                'provider': PROFILE['account_label'],
                'member_id': match.group(1),
                'url': search_url(replace(scope, attribute=(f'uploader_account={account_values[0]}',))),
            }
            visible_fields.add('uploader_account')
            if name:
                visible_fields.add('uploader_name')
    facts = []
    for key, field in fields.items():
        if key == 'browse_mode' or key in visible_fields or not field['values']:
            continue
        if key not in {'people', 'topics'}:
            facts.append(field)
            continue
        if not field['conflict']:
            entries = groups.setdefault('person' if key == 'people' else 'topic', {})
            for value in field['values']:
                if value and len(value) <= 300 and not any(char in value for char in '\n\r'):
                    if key == 'people' and value.casefold() in confirmed_names:
                        continue
                    entries[value] = search_url(replace(scope, attribute=(f'{key}={value}',)))

    has_note = False
    if 'eagle' in scope.sources and catalog._eagle_allowed():
        with catalog.database.engine.connect() as conn:
            has_note = bool(conn.execute(text("""
                SELECT 1 FROM catalog_origins o
                JOIN catalog_metadata_inputs m ON m.catalog_item_id=o.catalog_item_id
                    AND m.source=:prefix||o.source_key
                WHERE o.catalog_item_id=:id AND o.source_kind='eagle' AND o.stale=0
                LIMIT 1
            """), {'id': item_id, 'prefix': EAGLE_REFRESH_NOTE_PREFIX}).scalar())
    return {
        'tags': groups.get('tag', {}).items(),
        'groups': [
            {'kind': kind, 'label': label, 'entries': groups[kind].items()}
            for kind, label in (('person', '人物'), ('topic', '題材'), ('eagle_folder', '資料夾'))
            if groups.get(kind)
        ],
        'facts': facts,
        'uploader': uploader,
        'cast': cast,
        'cast_editing': editing,
        'cast_choices': cast_service.choices(item_id, cast_search, scope.mode) if editing else (),
        'cast_search': cast_search,
        'cast_search_args': [(key, value) for key, value in request.args.items(multi=True)
                             if key not in {"edit_cast", "cast_search"}],
        'cast_watch_url': url_for("catalog.video_watch", item_id=item_id),
        'cast_toggle_url': _watch_url("catalog.video_watch", item_id, editor=not editing) + "#video-cast",
        'cast_form_url': _watch_url("catalog.edit_video_cast", item_id, search=cast_search),
        'note_url': url_for('local.inventory_detail', item_id=item_id) + '#eagle-refresh-notes' if has_note else None,
    }
