"""Series candidates from numbered media in the local Catalog."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import json
import re
from unicodedata import normalize
from urllib.parse import parse_qs, urlsplit

from sqlalchemy import text

from src.file_handler.eagle_integration import _extract_folder_ids
from src.file_handler.paths import VIDEO_EXTENSIONS
from src.flowinone.ordering import natural_sort_key

from .aliases import normalized
from .bookmark_archive import origin_archive_sql
from .classification import own_fields
from .media import media_category_sql
from .modes import ModeService
from .query import _json


_ZH_DIGITS = '〇一二三四五六七八九'
_ZH_NUMBER = r'[一二兩三四五六七八九]?十[一二三四五六七八九]?|[零〇一二兩三四五六七八九]'
_MARKER = re.compile(
    rf'第\s*(?P<zh_number>[0-9]{{1,4}}|{_ZH_NUMBER})\s*(?P<zh_unit>[卷冊集話话章回部期])'
    r'|(?<![a-z0-9])(?:'
    r'(?:season\s+|s)(?P<season>[0-9]{1,3})\s*(?:episode\s+|ep\.?\s*|e)(?P<episode>[0-9]{1,4})'
    r'|(?P<en_unit>episode|ep|volume|vol|chapter|chap|ch|part)\.?\s*(?P<en_number>[0-9]{1,4})'
    r')(?![a-z0-9]|\.[0-9])',
    re.IGNORECASE,
)
_KINDS = {
    **dict.fromkeys(('卷', '冊', 'volume', 'vol'), 'volume'),
    **dict.fromkeys(('話', '话', '章', '回', 'chapter', 'chap', 'ch'), 'chapter'),
    **dict.fromkeys(('集', '期', 'episode', 'ep'), 'episode'),
    **dict.fromkeys(('部', 'part'), 'part'),
}
_LABELS = {'volume': '卷', 'chapter': '話', 'episode': '集', 'part': '部'}
_EXTENSIONS = re.compile(r'\.(?:' + '|'.join(sorted(VIDEO_EXTENSIONS | {'cbz', 'cbr', 'pdf'})) + r')$', re.I)
_RANGE_SEPARATOR = re.compile(r'^\s*[-–—~～至&,、+/]\s*')
_RANGE_END = re.compile(rf'(?:e?[0-9]{{1,4}}|{_ZH_NUMBER})(?=$|[\s)\]】》])', re.I)
_TITLE_EDGE = ' \t-–—_:：|·()[]【】（）「」『』《》〈〉'
_GENERIC_NAMES = {'album', 'albums', 'bookmarks bar', 'comics', 'downloads', 'manga', 'misc',
                  'video', 'videos', '其他', '下載', '全部', '未分類', '書籤列', '漫畫', '影片', '圖集', '雜項'}
_SEASON_FOLDER = re.compile(rf'(?:s|season)\s*[0-9]+|第\s*(?:[0-9]+|{_ZH_NUMBER})\s*季')
TIME_WINDOW = timedelta(days=7)


def _label(value):
    return normalize('NFKC', value or '').strip(_TITLE_EDGE)


def _key(value):
    return normalized(_label(value))


def _number(value):
    if value.isascii():
        return int(value)
    value = value.replace('兩', '二').replace('零', '〇')
    left, ten, right = value.partition('十')
    if ten:
        return 10 * (_ZH_DIGITS.index(left) if left else 1) + (_ZH_DIGITS.index(right) if right else 0)
    return _ZH_DIGITS.index(value)


@dataclass(frozen=True, order=True)
class Installment:
    kind: str
    season: int
    number: int

    @property
    def label(self):
        if self.kind == 'season':
            return f'S{self.season:02d}E{self.number:02d}'
        return f'第 {self.number} {_LABELS[self.kind]}'


def _numbered_name(title):
    title = _EXTENSIONS.sub('', normalize('NFKC', title or '').strip())
    marker = _MARKER.search(title.replace('两', '兩'))
    if not marker:
        return None
    tail = title[marker.end():].replace('两', '兩')
    separator = _RANGE_SEPARATOR.match(tail)
    if separator:
        end = separator.end()
        if _RANGE_END.match(tail, end) or _MARKER.match(tail, end):
            return None
    base = _label(title[:marker.start()])
    if marker['season']:
        installment = Installment('season', int(marker['season']), int(marker['episode']))
    else:
        unit = (marker['zh_unit'] or marker['en_unit']).casefold()
        installment = Installment(_KINDS[unit], 0, _number(marker['zh_number'] or marker['en_number']))
    return base, installment


def _folder_context(origins, folders):
    """Keep stable folder identities separate from display names."""
    locations, album_folder_name = {}, ''
    for origin in origins:
        source = origin['source_kind']
        metadata = _json(origin['metadata_json'], {})
        if source == 'eagle':
            if metadata.get('source_object') == 'folder':
                own_folder = folders.get(metadata.get('folder_id'), {})
                album_folder_name = own_folder.get('name') or album_folder_name
                folder_ids = [own_folder.get('parent_id') or metadata.get('parent_id')]
            else:
                folder_ids = _extract_folder_ids(metadata.get('folders'))
            for folder_id in folder_ids:
                if name := folders.get(folder_id, {}).get('name'):
                    locations[('eagle', folder_id)] = name
        elif source == 'local':
            parent, slash, _ = (origin['source_path'] or '').replace('\\', '/').rpartition('/')
            if slash and parent:
                root = parse_qs(urlsplit(origin['detail_uri'] or '').query).get('src', ['external'])[0]
                locations[('local', root, parent)] = parent.rsplit('/', 1)[-1]
        elif source == 'bookmarks':
            path = metadata.get('folder_path')
            if path:
                locations[('bookmarks', path)] = path.rsplit(' / ', 1)[-1]
    return locations, album_folder_name


def _date(value, indexed_at):
    if not value or value == indexed_at:
        return None
    try:
        if re.fullmatch(r'[0-9]{10}|[0-9]{13}', value):
            seconds = int(value) / (1000 if len(value) == 13 else 1)
            return datetime.fromtimestamp(seconds, tz=timezone.utc)
        time = datetime.fromisoformat(value)
        return time.astimezone(timezone.utc) if time.tzinfo else time.replace(tzinfo=timezone.utc)
    except (ValueError, OverflowError, OSError):
        return None


def _usable_folder_name(name):
    key = _key(name)
    return (key not in _GENERIC_NAMES and any(char.isalpha() for char in key)
            and not _SEASON_FOLDER.fullmatch(key) and not _numbered_name(name))


def _candidate(row, numbered, locations, fields, *, from_folder):
    base, installment = numbered
    series_field = fields.get('series', {})
    explicit = {_key(value): _label(value) for value in series_field.get('values', ()) if _key(value)}
    if len(explicit) > 1 or (series_field.get('user_override') and not explicit):
        return None
    if explicit:
        name, evidence = next(iter(explicit.values())), 'series'
    elif base and _key(base) not in _GENERIC_NAMES:
        name, evidence = base, 'name'
    else:
        usable = [name for name in locations.values() if _usable_folder_name(name)]
        if len(usable) != 1:
            return None
        name, evidence = _label(usable[0]), 'parent'
    matching = frozenset(folder for folder, location in locations.items() if _key(location) == _key(name))
    authors = fields.get('author') or fields.get('artist') or {}
    return {
        'id': row['id'], 'title': row['title'], 'media': row['media'], 'name': name,
        'installment': installment, 'evidence': evidence, 'from_folder': from_folder,
        'folders': matching, 'author': tuple(sorted({_key(value) for value in authors.get('values', ()) if _key(value)})),
        'date': _date(row['captured_at'], row['indexed_at']),
    }


def _partition(items, key):
    groups = defaultdict(list)
    for item in items:
        groups[key(item)].append(item)
    if len(groups) - (None in groups) <= 1:
        return [items]
    return [group for identity, group in groups.items() if identity is not None]


def _group(items):
    counts = Counter(item['installment'] for item in items)
    if len(counts) < 2:
        return None
    evidence = defaultdict(set)
    for item in items:
        evidence[item['evidence']].add(item['installment'])
    common_folders = frozenset.intersection(*(item['folders'] for item in items))
    common_authors = set.intersection(*(set(item['author']) for item in items))
    reasons = []
    if len(evidence['name']) >= 2:
        reasons.append('不同集數有相同主標題')
    if len(evidence['series']) >= 2:
        reasons.append('收藏的系列欄位相符')
    if common_folders:
        reasons.append('同一個以系列命名的資料夾')
    if common_authors:
        reasons.append('已有相同作者或創作者資料')
    if not reasons:
        reasons.append('不同集數的系列名相符')
    dates = [item['date'] for item in items if item['date'] is not None]
    if len(dates) == len(items) and max(dates) - min(dates) <= TIME_WINDOW:
        reasons.append('收錄時間相距 7 天內（輔助）')
    if len(counts) < len(items):
        reasons.append('有同集數的多筆收藏，版本待核對')
    evidence_labels = {'series': '系列分類欄位', 'name': '主標題符合系列名', 'parent': '以資料夾名稱作為系列名'}
    ordered = sorted(items, key=lambda item: (item['installment'], natural_sort_key(item['title']), item['id']))
    named = next((item for item in ordered if item['evidence'] == 'series'), ordered[0])
    return {
        'key': sha256(json.dumps(
            [named['name'], named['media'],
             [(item['id'], item['title'], item['installment'].kind,
               item['installment'].season, item['installment'].number) for item in ordered]],
            ensure_ascii=False,
        ).encode()).hexdigest(),
        'name': named['name'], 'media': named['media'], 'episode_count': len(counts), 'reasons': reasons,
        'entries': [
            {'id': item['id'], 'title': item['title'], 'episode': item['installment'].label,
             'installment': item['installment'], 'duplicate_episode': counts[item['installment']] > 1,
             'reason': evidence_labels[item['evidence']] + ('、Eagle 圖集資料夾中的集數' if item['from_folder']
                                                          else '、收藏標題中的集數')}
            for item in ordered
        ],
    }


def preview_series(database, *, connection=None):
    """Return candidates without contacting sources or saving membership."""
    if connection is None:
        with database.engine.connect() as conn:
            return preview_series(database, connection=conn)
    folders = ModeService.eagle_folders(connection)
    works, origins = {}, defaultdict(list)
    rows = connection.execute(text(f"""
        WITH media AS MATERIALIZED (
            SELECT i.id,i.title,i.captured_at,i.indexed_at,{media_category_sql(reviewed=True)} AS media
            FROM catalog_items i LEFT JOIN item_user_state u ON u.catalog_item_id=i.id
            WHERE i.is_deleted=0 AND COALESCE(u.hidden,0)=0
        )
        SELECT m.*,o.source_kind,o.source_path,o.detail_uri,o.metadata_json
        FROM media m JOIN catalog_origins o ON o.catalog_item_id=m.id
        WHERE m.media IN ('album','video') AND o.stale=0 AND {origin_archive_sql('o')}
        ORDER BY o.source_kind,o.source_key
    """)).mappings()
    for row in rows:
        works[row['id']] = row
        origins[row['id']].append(row)
    numbered = {}
    for item, row in works.items():
        locations, folder_name = _folder_context(origins[item], folders)
        title_match = _numbered_name(row['title'])
        match = title_match or _numbered_name(folder_name)
        if match:
            numbered[item] = (match, locations, title_match is None)
    fields = own_fields(connection, sorted(numbered))

    groups = defaultdict(list)
    for item, (match, locations, from_folder) in numbered.items():
        candidate = _candidate(works[item], match, locations, fields.get(item, {}), from_folder=from_folder)
        if candidate:
            groups[(candidate['media'], _key(candidate['name']), match[1].kind)].append(candidate)
    results = []
    for items in groups.values():
        for authors in _partition(items, lambda item: item['author'] or None):
            # Different named folder identities can be unrelated works with the same title.
            known_author = all(item['author'] for item in authors)
            explicit = all(item['evidence'] == 'series' for item in authors)
            by_folder = [authors] if known_author or explicit else _partition(
                authors, lambda item: item['folders'] or None,
            )
            for entries in by_folder:
                if group := _group(entries):
                    results.append(group)
    return sorted(results, key=lambda group: (natural_sort_key(group['name']), group['media'],
                                             group['entries'][0]['id']))
