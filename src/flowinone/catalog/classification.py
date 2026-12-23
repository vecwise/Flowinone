"""Source-preserving classification shared by items and albums.

Empty user values are intentional overrides; removing an override restores
source values. Parsing recognizes labelled values and exact tag aliases, never prose.
"""
from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from urllib.parse import urlsplit

from bs4 import BeautifulSoup
from sqlalchemy import text

from src.flowinone.identifiers import new_id, utc_now_text

from .tag_rules import classify_tags, description_tags

PARSER_VERSION = "4"
EAGLE_REFRESH_PREFIX = "eagle-refresh:"
EAGLE_REFRESH_NOTE_PREFIX = "eagle-refresh-404:"
EAGLE_VIDEO_FIELDS = {
    "uploader_name": ("發布者名稱", "multi", []),
    "uploader_account": ("發布者 ID 或帳號", "multi", []),
    "participation": ("參與形式", "select", ["單人", "雙人", "多人"]),
    "activity": ("行為標籤", "multi", []),
}


def eagle_refresh_data(description):
    if '"fieldCoverage"' not in description:
        return None
    try:
        data = json.loads(description).get("metadata")
    except (ValueError, AttributeError):
        return None
    return data if isinstance(data, dict) and isinstance(data.get("fieldCoverage"), dict) else None


def import_eagle_refresh(conn, item_id, *, source, description, url, data, refresh_index=True):
    """Record the refresh separately and merge only confirmed values."""
    coverage = data["fieldCoverage"]
    missing = data.get("sourceStatus") == "http_404"
    if missing:
        source = EAGLE_REFRESH_NOTE_PREFIX + source.removeprefix(EAGLE_REFRESH_PREFIX)
    fields = {field["key"]: field for field in definitions(conn)}
    now = utc_now_text()
    conn.execute(text("""INSERT INTO catalog_metadata_inputs VALUES(:id,:source,:url,:raw,:version,'{}')
        ON CONFLICT(catalog_item_id,source) DO UPDATE SET original_url=excluded.original_url,
        raw_description=excluded.raw_description,parser_version=excluded.parser_version"""),
        dict(id=item_id, source=source, url=url, raw=description, version=PARSER_VERSION))
    if missing or coverage.get("version") != 1:
        return
    statuses, values = coverage.get("statuses"), coverage.get("values")
    if not isinstance(statuses, dict) or not isinstance(values, dict):
        return
    for key in (*EAGLE_VIDEO_FIELDS, "people", "country", "topics", "censorship", "tags"):
        if statuses.get(key) != "found":
            continue
        value = values.get(key)
        if key == "tags":
            if isinstance(value, list):
                if _add_eagle_refresh_tags(conn, item_id, value, now) and refresh_index:
                    _refresh_tag_indexes(conn, item_id)
            continue
        if key == "uploader_account":
            if not isinstance(value, dict) or not all(
                isinstance(value.get(part), str) and value[part].strip() for part in ("kind", "value")
            ):
                continue
            try:
                value = [f"{domain_name(url)}:{value['kind'].strip()}:{value['value'].strip()}"]
            except ValueError:
                continue
        if not isinstance(value, list):
            continue
        field = fields.get(key)
        if field is None:
            if key not in EAGLE_VIDEO_FIELDS:
                continue
            label, kind, options = EAGLE_VIDEO_FIELDS[key]
            field = dict(label=label, kind=kind, options=options)
        try:
            incoming = clean_values(field, value)
        except ValueError:
            continue
        if not incoming:
            continue
        if key not in fields:
            conn.execute(text("INSERT OR IGNORE INTO catalog_fields VALUES(:key,:label,:kind,:options)"),
                         dict(key=key, label=field["label"], kind=field["kind"], options=dumps(field["options"])))
        current = list(conn.execute(text("""SELECT source,values_json FROM catalog_field_values
            WHERE catalog_item_id=:id AND field_key=:key"""), dict(id=item_id, key=key)).mappings())
        previous = [v for row in current if row["source"] == source for v in json.loads(row["values_json"])]
        if field["kind"] != "multi" and any(
            row["source"] == "user" or json.loads(row["values_json"]) for row in current
        ):
            continue
        combined = list(dict.fromkeys(previous + incoming))
        if combined and combined != previous:
            conn.execute(text("""INSERT INTO catalog_field_values VALUES(:id,:key,:source,:values,:now)
                ON CONFLICT(catalog_item_id,field_key,source) DO UPDATE SET values_json=excluded.values_json,
                updated_at=excluded.updated_at"""), dict(id=item_id, key=key, source=source, values=dumps(combined), now=now))


def _add_eagle_refresh_tags(conn, item_id, values, now):
    from .query import _normalize_tag

    changed = False
    for name in values:
        if not isinstance(name, str) or not (name := name.strip()) or len(name) > 160:
            continue
        normalized = _normalize_tag(name)
        conn.execute(text("INSERT OR IGNORE INTO catalog_tags VALUES(:id,:name,:normalized,:now)"),
                     dict(id=new_id(), name=name, normalized=normalized, now=now))
        inserted = conn.execute(text("""INSERT OR IGNORE INTO catalog_item_tags
            SELECT :item,id,'eagle-refresh',NULL,:now FROM catalog_tags WHERE normalized_name=:normalized"""),
            dict(item=item_id, normalized=normalized, now=now))
        changed |= bool(inserted.rowcount)
    return changed


def dumps(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def normalize_label(value):
    return " ".join(str(value).strip().casefold().split())


def domain_name(value):
    raw = str(value).strip().lower()
    if raw == '*':
        return raw
    try:
        domain = urlsplit(raw if '://' in raw else 'https://' + raw).hostname or ''
    except ValueError:
        domain = ''
    if not domain or not re.fullmatch(r'[a-z0-9.-]+', domain):
        raise ValueError('請輸入網站網域，例如 example.com。')
    return domain.removeprefix('www.')


def definitions(conn):
    return [{**dict(row), 'options': json.loads(row['options_json'])}
            for row in conn.execute(text("SELECT * FROM catalog_fields ORDER BY CASE key WHEN 'people' THEN 0 WHEN 'country' THEN 1 WHEN 'censorship' THEN 2 ELSE 3 END,key")).mappings()]


def clean_values(field, values):
    if not isinstance(values, list) or len(values) > 100 or any(not isinstance(v, str) for v in values):
        raise ValueError('欄位值必須是最多 100 筆的文字清單。')
    if any(len(v) > 300 for v in values):
        raise ValueError('每個欄位值最多 300 字。')
    result = list(dict.fromkeys(v.strip() for v in values if v.strip()))
    if field['kind'] in {'text', 'select'} and len(result) > 1:
        raise ValueError(f"{field['label']}只能填一個值。")
    if field['kind'] == 'select' and any(v not in field['options'] for v in result):
        raise ValueError(f"{field['label']}的值不在選項中。")
    return result


def labelled_values(description, *, include_previous=True):
    """Read JSON objects, HTML definition/table rows, and label: value lines."""
    try:
        parsed = json.loads(description)
        if isinstance(parsed, dict):
            pairs = {}

            def flatten(data, prefix='', depth=0):
                for key, value in data.items():
                    path = prefix + str(key)
                    if isinstance(value, dict) and depth < 5:
                        flatten(value, path + '.', depth + 1)
                    elif isinstance(value, list) and value and all(isinstance(v, dict) and isinstance(v.get('name'), str) for v in value):
                        # Typed source tags retain their category instead of mixing
                        # performers with general topics. Paths are mappable in UI.
                        groups = defaultdict(list)
                        for entry in value:
                            groups[str(entry.get('type') or '')].append(entry['name'])
                        for kind, names in groups.items():
                            pairs[path + ('.' + kind if kind else '')] = names
                    else:
                        pairs[path] = value

            flatten(parsed)
            metadata = parsed.get("metadata")
            previous = parsed.get("previousAnnotation")
            if (include_previous and parsed.get("schemaVersion") == 1
                    and isinstance(metadata, dict) and metadata.get("mediaType") in ("album", "comic")
                    and isinstance(previous, str)):
                for key, value in labelled_values(previous, include_previous=False).items():
                    pairs.setdefault(key, value)
            return pairs
    except (ValueError, TypeError):
        pass
    if not re.search(r'</?[a-zA-Z][^>]*>', description or ''):
        if re.fullmatch(r'\s*https?://\S+\s*', description or ''):
            return {}
        return {match[1].strip(): match[2] for line in (description or '').splitlines()
                if (match := re.match(r'^\s*([^:：]{1,80})\s*[:：]\s*(.*?)\s*$', line))}
    soup = BeautifulSoup(description or '', 'html.parser')
    pairs = {}
    for row in soup.select('tr'):
        cells = row.find_all(['th', 'td'], recursive=False)
        if len(cells) >= 2:
            pairs[cells[0].get_text(' ', strip=True).rstrip(':：')] = cells[1].get_text('、', strip=True)
    for label in soup.select('dt'):
        value = label.find_next_sibling('dd')
        if value:
            pairs[label.get_text(' ', strip=True).rstrip(':：')] = value.get_text('、', strip=True)
    # Inline markup must not split a single labelled line into unrelated lines.
    for br in soup.find_all('br'):
        br.replace_with('\n')
    for block in soup.find_all(['p', 'div', 'li']):
        block.append('\n')
    for line in soup.get_text().splitlines():
        match = re.match(r'^\s*([^:：]{1,80})\s*[:：]\s*(.*?)\s*$', line)
        if match:
            pairs.setdefault(match[1].strip(), match[2])
    return pairs


def parse_description(conn, description, url):
    if not description:
        return {}, {}
    pairs = labelled_values(description)
    if not pairs:
        return {}, {}
    if not url:
        # Some crawlers keep the page URL only inside their JSON envelope.
        url = next((pairs[key] for key in ('galleryUrl', 'url', 'metadata.url', 'metadata.page_url')
                    if isinstance(pairs.get(key), str) and pairs[key].startswith(('https://', 'http://'))), '')
    try:
        domain = domain_name(url) if url else ''
    except ValueError:
        domain = ''
    mappings = {}
    # Exact website mappings deliberately override global aliases.
    for row in conn.execute(text("SELECT * FROM catalog_field_mappings WHERE domain IN ('*',:domain) ORDER BY CASE WHEN domain='*' THEN 0 ELSE 1 END"), {'domain': domain}).mappings():
        mappings[row['source_label']] = row['field_key']
    fields = {f['key']: f for f in definitions(conn)}
    values, unknown = defaultdict(list), {}
    for label, raw in pairs.items():
        key = mappings.get(normalize_label(label))
        if not key:
            unknown[label] = raw
            continue
        field = fields[key]
        if raw is None:
            continue
        if not isinstance(raw, (str, list)) and not (key == 'censorship' and isinstance(raw, bool)):
            unknown[label] = raw
            continue
        candidates = raw if isinstance(raw, list) else [str(raw)]
        if any(not isinstance(v, str) for v in candidates):
            unknown[label] = raw
            continue
        if field['kind'] == 'multi' and not isinstance(raw, list):
            candidates = [part.strip() for v in candidates for part in re.split(r'[,，、;；|/]', v) if part.strip()]
        if key == 'censorship':
            aliases = {'censored': '有碼', 'yes': '有碼', 'true': '有碼', '有码': '有碼',
                       'uncensored': '無碼', 'no': '無碼', 'false': '無碼', '无码': '無碼',
                       '無修正': '無碼', 'unknown': '未知'}
            candidates = [aliases.get(normalize_label(v), v.strip()) for v in candidates]
        if key == 'browse_mode':
            aliases = {'h': 'NSFW', 'non-h': 'General', 'nsfw': 'NSFW', 'general': 'General', 'music': 'music'}
            candidates = [aliases.get(normalize_label(v), v.strip()) for v in candidates]
        try:
            cleaned = clean_values(field, candidates)
            if not cleaned:
                continue
            combined = list(dict.fromkeys(values[key] + cleaned))
            # Conflicting single-valued labels remain unresolved rather than picking one.
            if field['kind'] != 'multi' and len(combined) > 1:
                unknown[label] = raw
                values[key] = combined
            else:
                values[key] = combined
        except ValueError:
            unknown[label] = raw
    return dict(values), unknown


def import_metadata(conn, item_id, *, source, description, url='', tags=None):
    if source.startswith(EAGLE_REFRESH_NOTE_PREFIX):
        return
    if source.startswith(("eagle:", EAGLE_REFRESH_PREFIX)):
        data = eagle_refresh_data(description)
        if data is not None:
            refresh = source if source.startswith(EAGLE_REFRESH_PREFIX) else EAGLE_REFRESH_PREFIX + source.removeprefix("eagle:")
            return import_eagle_refresh(conn, item_id, source=refresh, description=description, url=url, data=data)
        if source.startswith(EAGLE_REFRESH_PREFIX):
            return
    parsed, unknown = parse_description(conn, description, url)
    if source.startswith('eagle:'):
        if tags is None:
            # Album member-union and personal tags must never become source facts.
            tags = conn.execute(text('''SELECT t.name FROM catalog_item_tags it
                JOIN catalog_tags t ON t.id=it.tag_id
                WHERE it.catalog_item_id=:id AND it.source='eagle' '''), {'id': item_id}).scalars().all()
        for key, values in classify_tags([*tags, *description_tags(labelled_values(description))]).items():
            # Explicit source fields win; user rows are resolved separately and
            # are never deleted or updated here, including intentional empties.
            parsed.setdefault(key, values)
    conn.execute(text('DELETE FROM catalog_field_values WHERE catalog_item_id=:id AND source=:source'),
                 {'id': item_id, 'source': source})
    for key, values in parsed.items():
        conn.execute(text('INSERT INTO catalog_field_values VALUES(:id,:key,:source,:values,:now)'),
                     {'id': item_id, 'key': key, 'source': source, 'values': dumps(values), 'now': utc_now_text()})
    conn.execute(text('''INSERT INTO catalog_metadata_inputs VALUES(:id,:source,:url,:raw,:version,:unknown)
        ON CONFLICT(catalog_item_id,source) DO UPDATE SET original_url=excluded.original_url,
        raw_description=excluded.raw_description,parser_version=excluded.parser_version,
        unrecognized_json=excluded.unrecognized_json'''),
        {'id': item_id, 'source': source, 'url': url, 'raw': description,
         'version': PARSER_VERSION, 'unknown': dumps(unknown)})


def own_fields(conn, item_ids):
    """Batch resolve user > source values, retaining conflicts and provenance."""
    if not item_ids:
        return {}
    if len(item_ids) > 400:
        result = {}
        for start in range(0, len(item_ids), 400):
            result.update(own_fields(conn, item_ids[start:start + 400]))
        return result
    params = {f'i{n}': value for n, value in enumerate(dict.fromkeys(item_ids))}
    marks = ','.join(':' + key for key in params)
    grouped = defaultdict(lambda: defaultdict(list))
    for row in conn.execute(text(f'SELECT * FROM catalog_field_values WHERE catalog_item_id IN ({marks}) ORDER BY source'), params).mappings():
        grouped[row['catalog_item_id']][row['field_key']].append(dict(row))
    fields = {f['key']: f for f in definitions(conn)}
    result = {}
    from .aliases import AliasMap
    aliases=AliasMap(conn)
    for item, data in grouped.items():
        result[item] = {}
        for key, rows in data.items():
            selected = [r for r in rows if r['source'] == 'user'] or rows
            values = list(dict.fromkeys(v for row in selected for v in json.loads(row['values_json'])))
            raw_values=values
            if key in {'people','author','artist'}:
                values=list(dict.fromkeys(aliases.canonical('people',v) for v in values))
            result[item][key] = {'key': key, 'label': fields[key]['label'], 'kind': fields[key]['kind'],
                                 'values': values, 'raw_values':raw_values,'sources': [r['source'] for r in selected],
                                 'conflict': fields[key]['kind'] != 'multi' and len(values) > 1,
                                 'user_override': selected[0]['source'] == 'user'}
    return result


def describe_many(conn, item_ids):
    """Resolve direct, common, and inherited values without copying to children.

    Only direct album values are inherited. A member's missing value therefore
    cannot be filled from the very aggregate being calculated.
    """
    if not item_ids:
        return {}
    params = {f'd{n}': value for n, value in enumerate(item_ids)}
    marks = ','.join(':' + key for key in params)
    membership = list(conn.execute(text(f'''SELECT m.album_id,m.member_id,a.title album_title
        FROM catalog_album_members m JOIN catalog_items a ON a.id=m.album_id
        JOIN catalog_items i ON i.id=m.member_id
        WHERE (m.album_id IN ({marks}) OR m.member_id IN ({marks}))
        AND a.is_deleted=0 AND i.is_deleted=0
        AND EXISTS(SELECT 1 FROM catalog_origins o WHERE o.catalog_item_id=a.id AND o.source_kind='eagle' AND o.stale=0)
        AND EXISTS(SELECT 1 FROM catalog_origins o WHERE o.catalog_item_id=i.id AND o.source_kind='eagle' AND o.stale=0)'''), params).mappings())
    related = list(dict.fromkeys([*item_ids, *(r['album_id'] for r in membership), *(r['member_id'] for r in membership)]))
    own = own_fields(conn, related)
    tags = defaultdict(set)
    user_tags = defaultdict(set)
    for start in range(0, len(related), 400):
        chunk = {f't{n}': value for n, value in enumerate(related[start:start + 400])}
        placeholders = ','.join(':' + key for key in chunk)
        for row in conn.execute(text(f'''SELECT it.catalog_item_id,it.source,t.name FROM catalog_item_tags it
            JOIN catalog_tags t ON t.id=it.tag_id WHERE it.catalog_item_id IN ({placeholders})
            AND it.source!='eagle_folder_member' '''), chunk).mappings():
            tags[row['catalog_item_id']].add(row['name'])
            if row['source'] == 'user':
                user_tags[row['catalog_item_id']].add(row['name'])
    members, parents = defaultdict(list), defaultdict(list)
    for row in membership:
        members[row['album_id']].append(row['member_id'])
        parents[row['member_id']].append(row['album_id'])
    result = {}
    for item in item_ids:
        common, member_fields, inherited = {}, {}, {}
        children = members[item]
        field_keys = {key for child in children for key in own.get(child, {})}
        for key in sorted(field_keys):
            present = [own.get(child, {}).get(key) for child in children]
            sample = next(value for value in present if value is not None)
            counts = Counter(v for value in present if value for v in value['values'])
            shared = [v for v, count in counts.items() if count == len(children)]
            mixed = sample['kind'] != 'multi' and (len(counts) > 1 or any(value and value['conflict'] for value in present))
            member_fields[key] = {'label': sample['label'], 'counts': dict(counts), 'total': len(children),
                                  'missing': sum(not value or not value['values'] for value in present), 'mixed': mixed}
            if shared and not mixed:
                common[key] = {**sample, 'values': shared, 'sources': ['album_members'], 'user_override': False}
        for parent in parents[item]:
            for key, value in own.get(parent, {}).items():
                if key not in own.get(item, {}):
                    entry = inherited.setdefault(key, {**value, 'values': [], 'sources': [], 'album_ids': [], 'user_override': False})
                    entry['values'] = list(dict.fromkeys(entry['values'] + value['values']))
                    entry['sources'].append('album:' + parent)
                    entry['album_ids'].append(parent)
                    entry['conflict'] = entry['kind'] != 'multi' and len(entry['values']) > 1
        tag_counts = Counter(tag for child in children for tag in tags[child])
        common_tags = sorted(tag for tag, count in tag_counts.items() if count == len(children))
        direct = own.get(item, {})
        result[item] = {'own': direct, 'common': common, 'inherited': inherited,
                        'albums': [{'id': r['album_id'], 'title': r['album_title']} for r in membership if r['member_id'] == item],
                        'user_tags': sorted(user_tags[item]),
                        'fields': {**inherited, **common, **direct}, 'member_fields': member_fields,
                        'tags': {'own': sorted(tags[item]), 'common': common_tags,
                                 'members': [{'name': tag, 'count': count, 'total': len(children)} for tag, count in sorted(tag_counts.items())]},
                        'member_count': len(children)}
    return result


def decorate_items(conn, items):
    descriptions = describe_many(conn, [item['id'] for item in items])
    from .aliases import AliasMap
    aliases=AliasMap(conn)
    for item in items:
        item['classification'] = descriptions[item['id']]
        if item['item_type'] == 'album':
            tags = item['classification']['tags']
            item['tags'] = sorted(set(tags['own'] + tags['common']))
        item['tags']=list(dict.fromkeys(aliases.canonical('tag',v) for v in item.get('tags',[])))
    return items


def parse_attributes(raw):
    if isinstance(raw, str):
        raw = [raw]
    raw = [value for value in (raw or ()) if value]
    if len(raw) > 40:
        raise ValueError('最多套用 40 個分類條件。')
    result = []
    for value in raw:
        if not value:
            continue
        if not isinstance(value, str) or not re.fullmatch(r'[a-z][a-z0-9_]{0,63}=.{1,300}', value):
            raise ValueError('分類條件格式應為 field=value。')
        result.append(value)
    return tuple(dict.fromkeys(result))


def country_filter_mode(value, attributes=()):
    # Old multi-country URLs meant AND. New controls always submit an explicit
    # mode, defaulting to ANY when the user first selects countries.
    if not value:
        return 'all' if sum(v.startswith('country=') for v in attributes) > 1 else 'any'
    return 'all' if value == 'all' else 'any'


def filter_sql(attributes, scope='effective', country_mode=None, *, choice=None, item='i.id'):
    """Bound predicates match the same precedence used by describe_many."""
    clauses, countries, params = [], [], {}
    attributes = parse_attributes(attributes)
    country_mode = country_filter_mode(country_mode, attributes)
    fields = []
    for number, attribute in enumerate(attributes):
        key, value = attribute.split('=', 1)
        prefix = f'classification_{number}'
        params[prefix + '_key'], params[prefix + '_value'] = key, value
        fields.append((key, ':' + prefix + '_key', ':' + prefix + '_value'))
    if choice:
        key, value_expression = choice
        params['classification_choice_key'] = key
        fields.append((key, ':classification_choice_key', value_expression))
    for key, fk, fv in fields:

        def resolved(item):
            return f'''SELECT v.values_json FROM catalog_field_values v
                WHERE v.catalog_item_id={item} AND v.field_key={fk}
                AND (v.source='user' OR NOT EXISTS(SELECT 1 FROM catalog_field_values u
                WHERE u.catalog_item_id={item} AND u.field_key={fk} AND u.source='user'))'''

        def direct(item):
            data = resolved(item)
            from .aliases import person_sql
            match=f'{person_sql("j.value")}={person_sql(fv)}' if key in {'people','author','artist'} else f'j.value={fv}'
            return f'''(EXISTS(SELECT 1 FROM ({data}) vals,json_each(vals.values_json) j WHERE {match})
                AND ((SELECT kind FROM catalog_fields WHERE key={fk})='multi'
                OR (SELECT COUNT(DISTINCT j.value) FROM ({data}) vals,json_each(vals.values_json) j)<=1))'''

        active = '''JOIN catalog_items a ON a.id=m.album_id JOIN catalog_items child ON child.id=m.member_id
            WHERE a.is_deleted=0 AND child.is_deleted=0
            AND EXISTS(SELECT 1 FROM catalog_origins ao WHERE ao.catalog_item_id=a.id AND ao.source_kind='eagle' AND ao.stale=0)
            AND EXISTS(SELECT 1 FROM catalog_origins co WHERE co.catalog_item_id=child.id AND co.source_kind='eagle' AND co.stale=0)'''
        children = f'FROM catalog_album_members m {active} AND m.album_id={item}'
        if scope == 'members':
            clause = direct('m.member_id')
        else:
            own_exists = f'EXISTS(SELECT 1 FROM catalog_field_values WHERE catalog_item_id={item} AND field_key={fk})'
            common = f'(EXISTS(SELECT 1 {children}) AND NOT EXISTS(SELECT 1 {children} AND NOT {direct("m.member_id")}))'
            parents = f'FROM catalog_album_members m {active} AND m.member_id={item}'
            # A scalar inherited from disagreeing albums is mixed, not a match.
            inherited = f'''(EXISTS(SELECT 1 {parents} AND {direct('m.album_id')})
                AND ((SELECT kind FROM catalog_fields WHERE key={fk})='multi' OR
                (SELECT COUNT(DISTINCT j.value) FROM catalog_album_members m
                JOIN catalog_field_values v ON v.catalog_item_id=m.album_id JOIN json_each(v.values_json) j
                {active} AND m.member_id={item} AND v.field_key={fk}
                AND (v.source='user' OR NOT EXISTS(SELECT 1 FROM catalog_field_values u WHERE u.catalog_item_id=a.id AND u.field_key={fk} AND u.source='user')))<=1))'''
            clause = f'({direct(item)} OR (NOT {own_exists} AND ({common} OR {inherited})))'
        (countries if key == 'country' else clauses).append(clause)
    if countries and scope == 'members' and country_mode == 'all':
        # Each country may belong to a different direct member of this album.
        # Keep other field predicates together on each qualifying member.
        return ' AND '.join(
            f"EXISTS(SELECT 1 {children} AND {' AND '.join([*clauses, country])})"
            for country in countries
        ), params
    if countries:
        clauses.append('(' + (' OR ' if country_mode == 'any' else ' AND ').join(countries) + ')')
    if clauses and scope == 'members':
        return f"EXISTS(SELECT 1 {children} AND {' AND '.join(clauses)})", params
    return ' AND '.join(clauses) or '1=1', params


def field_choices(conn):
    fields = definitions(conn)
    from .aliases import AliasMap
    aliases=AliasMap(conn)
    for field in fields:
        field['choices'] = list(dict.fromkeys(field['options'] + list(conn.execute(text('''
            SELECT DISTINCT j.value FROM catalog_field_values v,json_each(v.values_json) j
            WHERE v.field_key=:key ORDER BY j.value'''), {'key': field['key']}).scalars())))
        if field['key'] in {'people','author','artist'}:
            field['choices']=list(dict.fromkeys(aliases.canonical('people',v) for v in field['choices']))
    return fields


class ClassificationService:
    def __init__(self, database):
        self.database = database

    def _changed(self):
        from .browse import CatalogService
        CatalogService.mark_browse_data_changed(self.database)

    def settings(self):
        with self.database.engine.connect() as conn:
            return {'fields': definitions(conn), 'mappings': [dict(r) for r in conn.execute(text(
                'SELECT * FROM catalog_field_mappings ORDER BY domain,source_label')).mappings()]}

    def save_field(self, key, label, kind, options):
        key, label = str(key).strip(), str(label).strip()
        if not re.fullmatch(r'[a-z][a-z0-9_]{0,63}', key) or not label or len(label) > 80:
            raise ValueError('欄位代號請用小寫英文字母、數字與底線；名稱最多 80 字。')
        if kind not in {'multi', 'text', 'select'}:
            raise ValueError('未知的欄位類型。')
        if not isinstance(options, list) or len(options) > 100 or any(not isinstance(v, str) or not v.strip() or len(v) > 300 for v in options):
            raise ValueError('選項格式錯誤。')
        options = list(dict.fromkeys(v.strip() for v in options))
        if kind == 'select' and not options:
            raise ValueError('單選欄位需要選項。')
        with self.database.write_transaction() as conn:
            previous = conn.execute(text('SELECT * FROM catalog_fields WHERE key=:key'), {'key': key}).mappings().first()
            if previous and (kind != previous['kind'] or options != json.loads(previous['options_json'])):
                raise ValueError('既有欄位的類型與選項固定；請新增另一個欄位以保留資料意義。')
            conn.execute(text('''INSERT INTO catalog_fields VALUES(:key,:label,:kind,:options)
                ON CONFLICT(key) DO UPDATE SET label=excluded.label'''),
                {'key': key, 'label': label, 'kind': kind, 'options': dumps(options)})
        self._changed()

    def save_mapping(self, domain, source_label, key):
        domain, label = domain_name(domain), normalize_label(source_label)
        if not label or len(label) > 80:
            raise ValueError('來源欄位名稱最多 80 字。')
        with self.database.write_transaction() as conn:
            if not conn.execute(text('SELECT 1 FROM catalog_fields WHERE key=:key'), {'key': key}).scalar():
                raise ValueError('找不到分類欄位。')
            conn.execute(text('''INSERT INTO catalog_field_mappings VALUES(:domain,:label,:key)
                ON CONFLICT(domain,source_label) DO UPDATE SET field_key=excluded.field_key'''),
                {'domain': domain, 'label': label, 'key': key})
            self._reparse(conn)
        self._changed()

    def delete_mapping(self, domain, source_label):
        with self.database.write_transaction() as conn:
            conn.execute(text('DELETE FROM catalog_field_mappings WHERE domain=:domain AND source_label=:label'),
                         {'domain': domain_name(domain), 'label': normalize_label(source_label)})
            self._reparse(conn)
        self._changed()

    @staticmethod
    def _reparse(conn):
        # Upgrade existing indexes locally; never fetch Eagle or change raw text.
        conn.execute(text('''INSERT OR IGNORE INTO catalog_metadata_inputs
            SELECT i.id,'eagle:'||o.source_key,COALESCE(o.original_url,''),COALESCE(i.description,''),'0','{}'
            FROM catalog_origins o JOIN catalog_items i ON i.id=o.catalog_item_id WHERE o.source_kind='eagle' '''))
        rows = conn.execute(text('SELECT * FROM catalog_metadata_inputs')).mappings().all()
        tags = defaultdict(list)
        for row in conn.execute(text('''SELECT it.catalog_item_id,t.name FROM catalog_item_tags it
            JOIN catalog_tags t ON t.id=it.tag_id WHERE it.source='eagle' ''')).mappings():
            tags[row['catalog_item_id']].append(row['name'])
        for row in rows:
            import_metadata(conn, row['catalog_item_id'], source=row['source'],
                            description=row['raw_description'], url=row['original_url'],
                            tags=tags[row['catalog_item_id']])
        return len(rows)

    def reparse(self):
        with self.database.write_transaction() as conn:
            count = self._reparse(conn)
        self._changed()
        return count

    def update(self, item_id, values, *, reset=(), tags=None):
        if not isinstance(values, dict) or len(values) > 100:
            raise ValueError('分類欄位格式錯誤。')
        with self.database.write_transaction() as conn:
            if not conn.execute(text('''SELECT 1 FROM catalog_items i WHERE id=:id
                AND EXISTS(SELECT 1 FROM catalog_origins o WHERE o.catalog_item_id=i.id)'''), {'id': item_id}).scalar():
                raise LookupError(item_id)
            fields = {f['key']: f for f in definitions(conn)}
            if set(values) & set(reset) or any(k not in fields for k in [*values, *reset]):
                raise ValueError('欄位不存在，或同時要求覆寫與還原。')
            cleaned = {key: clean_values(fields[key], vals) for key, vals in values.items()}
            for key in reset:
                conn.execute(text("DELETE FROM catalog_field_values WHERE catalog_item_id=:id AND field_key=:key AND source='user'"), {'id': item_id, 'key': key})
            for key, vals in cleaned.items():
                conn.execute(text('''INSERT INTO catalog_field_values VALUES(:id,:key,'user',:values,:now)
                    ON CONFLICT(catalog_item_id,field_key,source) DO UPDATE SET values_json=excluded.values_json,updated_at=excluded.updated_at'''),
                    {'id': item_id, 'key': key, 'values': dumps(vals), 'now': utc_now_text()})
            if tags is not None:
                self._replace_tags(conn, item_id, tags)
            if 'browse_mode' in values or 'browse_mode' in reset:
                from src.flowinone.bookmarks.auto_tags import refresh_bookmark_tags
                refresh_bookmark_tags(conn, {item_id})
            if {'people','artist','author','browse_mode'}.intersection([*values,*reset]):
                from .person_registry import refresh
                refresh(conn)
        self._changed()

    def replace_tags(self, item_id, tags):
        self.update(item_id, {}, tags=tags)

    @staticmethod
    def _replace_tags(conn, item_id, tags):
        from .query import _normalize_tag
        if not isinstance(tags, list) or len(tags) > 100 or any(not isinstance(v, str) or len(v) > 160 for v in tags):
            raise ValueError('標籤最多 100 個，每個最多 160 字。')
        conn.execute(text("DELETE FROM catalog_item_tags WHERE catalog_item_id=:id AND source='user'"), {'id': item_id})
        for name in dict.fromkeys(value.strip() for value in tags if value.strip()):
            normalized = _normalize_tag(name)
            conn.execute(text('INSERT OR IGNORE INTO catalog_tags VALUES(:id,:name,:normalized,:now)'),
                         {'id': new_id(), 'name': name, 'normalized': normalized, 'now': utc_now_text()})
            conn.execute(text("INSERT OR IGNORE INTO catalog_item_tags SELECT :item,id,'user',NULL,:now FROM catalog_tags WHERE normalized_name=:name"),
                         {'item': item_id, 'name': normalized, 'now': utc_now_text()})
        _refresh_tag_indexes(conn, item_id)


def _refresh_tag_indexes(conn, item_id, *, find_document=None):
    from .fts import CatalogSearchIndex
    parents = list(conn.execute(text('SELECT album_id FROM catalog_album_members WHERE member_id=:id'), {'id': item_id}).scalars())
    for album in parents:
        conn.execute(text("DELETE FROM catalog_item_tags WHERE catalog_item_id=:id AND source='eagle_folder_member'"), {'id': album})
        conn.execute(text('''INSERT OR IGNORE INTO catalog_item_tags
            SELECT :id,it.tag_id,'eagle_folder_member',NULL,:now FROM catalog_album_members m
            JOIN catalog_items i ON i.id=m.member_id JOIN catalog_item_tags it ON it.catalog_item_id=i.id
            WHERE m.album_id=:id AND i.is_deleted=0 AND it.source!='eagle_folder_member' '''), {'id': album, 'now': utc_now_text()})
    index = CatalogSearchIndex(conn)
    find_document = find_document or index.get
    for target in [item_id, *parents]:
        previous = find_document(target)
        if previous:
            tags = ' '.join(conn.execute(text('SELECT DISTINCT t.name FROM catalog_tags t JOIN catalog_item_tags it ON it.tag_id=t.id WHERE it.catalog_item_id=:id'), {'id': target}).scalars())
            index.replace(target, previous=previous, title=previous['title'], description=previous['description'],
                          tags=tags, extracted_text=previous['extracted_text'])
