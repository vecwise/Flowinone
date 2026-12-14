"""Retrieve weakly indexed albums using distinctive title evidence."""

from collections import Counter
from functools import lru_cache
import json
import re
from unicodedata import normalize

from sqlalchemy import text

from src.allinone_core.providers import PROFILE
from .recommendation_tag_roles import ALBUM_ORGANIZATION_TAGS, ALBUM_SITE_LABELS, album_context_tag, translation_credit
from .site_domains import site_domain_from_url

_SEPARATORS = re.compile(r'\s*(?:[|｜·–—]|(?<!\w)-|-(?!\w)|(?<=[\u3400-\u9fff])-(?=[A-Za-z]))\s*')
_LATIN = re.compile(r'\b[A-Za-z]{3,}\b')
_CJK = re.compile(r'[\u3041-\u30ff\u3400-\u9fff]+')
_SOURCE_WORDS = re.compile(r'專[註注]分享[漢汉]化本子|(?:中國|中国)翻[譯译]|漢化版|简体版|繁體版|列表|dl版', re.I)
_DOMAIN_IN_TITLE = re.compile(r'(?<![\w.])(?:[\w-]+\.)+[a-z]{2,}(?![\w.])', re.I)
_MAGAZINE_ISSUE = re.compile(
    r'\([^)]*(?:コミック|comic magazine|漫畫雜誌|漫画杂志)[^)]*(?:vol\.?\s*\d+|月号)[^)]*\)', re.I
)
_BRACKETED_CREDIT = re.compile(r'\[[^\[\]]*\]|【[^【】]*】|\([^()]*\)')
_INSTALLMENT = re.compile(
    r'(?:(?P<kind>\b(?:vol(?:ume)?|chap(?:ter)?|ep(?:isode)?|part|set)\.?\s*)(?P<arabic>\d{1,5})(?!\d)'
    r'|第\s*(?P<chapter>[0-9]{1,5}|[零〇一二三四五六七八九十百]{1,5})\s*[話话回集章]'
    r'|\(\s*(?P<parenthesized>[0-9]{1,5}|[零〇一二三四五六七八九十百]{1,5})\s*\))',
    re.I,
)
_INSTALLMENT_RANGE = re.compile(
    r'^\s*(?:[~～至]|[-–—]\s*(?:(?:vol(?:ume)?|chap(?:ter)?|ep(?:isode)?|part|set)\.?\s*)?\d)', re.I
)
_BARE_TRANSLATION_CREDIT = re.compile(
    r'^(?:.{1,48}[漢汉]化[組组]|(?:[漢汉]化|翻[譯译])\s*[:：].+|(?:translated|translation)\s+by\s+.+)$', re.I
)
_CJK_NUMBERS = dict(zip('零一二三四五六七八九', range(10)))
_GENERIC = set(
    'the and with her his she him from into are was this that these gets after before during then while '
    'takes taking take puts showing shows show looking looks adult amateur '
    'teen young girl woman lady baby babe beauty lovely cute beautiful hot photo photos picture '
    'pictures gallery images imageset photobook posing poses posed model natural body petite skinny '
    'face life day bed blonde brunette mature beautiful original classic vol set more first '
    'new old temp download collection serial mirror exclusive sponsored chapter full part pics view '
    'finally almost really totally complete after copy account just posts post official story strips '
    'fotos foto fotografia fotografias imagens imagem'.split()
) | set(PROFILE.get('stop_words', ()))
_TITLE_NOISE = re.compile('|'.join(map(re.escape, (
    *PROFILE.get('title_noise', ()), '圖集', '图集', '套圖', '套图', '無修正', '无修正', '連載', '连载',
))))
_PHOTOGRAPHY = re.compile(r'攝影|摄影|寫真|写真|拍[攝摄照]|photoshoot|photobook|portrait|poses?|photography|套[圖图]')
_COMIC = re.compile(r'漫畫|漫画|同人誌|同人志|コミック|\b(?:manga|comic|doujin)\b|第\s*\d+\s*[話话]')
_ACTIVITIES = {
    '舞蹈': re.compile(r'舞蹈|舞姿|[豔艷艳熱热]舞|跳舞|\b(?:dance|dances|dancing)\b'),
    '潛水': re.compile(r'潛水|潜水|\b(?:scuba|snorkeling|snorkelling)\b'),
    '滑雪': re.compile(r'滑雪|\bskiing\b'),
}
_CONTEXT_LABELS = sorted(ALBUM_SITE_LABELS | ALBUM_ORGANIZATION_TAGS, key=lambda label: (-len(label), label))


def _strip_translation(title):
    return _BRACKETED_CREDIT.sub(lambda match: ' ' if translation_credit(match[0]) else match[0], title)


def _installment_number(value):
    if value.isdecimal():
        return int(value)
    value = value.replace('〇', '零')
    if all(char in _CJK_NUMBERS for char in value):
        return int(''.join(str(_CJK_NUMBERS[char]) for char in value))
    total = digit = 0
    for char in value:
        if char in _CJK_NUMBERS:
            digit = _CJK_NUMBERS[char]
        else:
            total += (digit or 1) * (10 if char == '十' else 100)
            digit = 0
    return total + digit


@lru_cache(maxsize=4096)
def album_installment_key(title, domain=''):
    """Identify a numbered work independently of site suffixes and credits."""
    title = _MAGAZINE_ISSUE.sub(' ', _strip_translation(normalize('NFKC', title or '')))
    first = _INSTALLMENT.search(title)
    if first and _INSTALLMENT_RANGE.match(title[first.end():]):
        return None
    parts = [part for part in _SEPARATORS.split(title) if not album_context_tag(part.strip(' []()'), domain)]
    for part in parts:
        match = _INSTALLMENT.search(part)
        if not match:
            continue
        if _INSTALLMENT_RANGE.match(part[match.end():]):
            return None
        stem = re.sub(r'[^\w]+', '', _DOMAIN_IN_TITLE.sub(' ', part[:match.start()]).casefold())
        if len(stem) < 4:
            continue
        label = (match.group('kind') or '').strip().removesuffix('.').lower()
        kind = ('volume' if label.startswith('vol') else 'chapter' if label.startswith('chap')
                else 'episode' if label.startswith('ep') or match.group('chapter') else label or 'number')
        number = _installment_number(match.group('arabic') or match.group('chapter') or match.group('parenthesized'))
        return stem, kind, number
    return None


def album_installment_keys(conn, ids):
    if not ids:
        return {}
    rows = conn.execute(text('''SELECT id,title,original_url FROM catalog_items
        WHERE id IN (SELECT value FROM json_each(:ids))'''), {'ids': json.dumps(sorted(ids))}).mappings()
    return {row['id']: key for row in rows
            if (key := album_installment_key(row['title'], site_domain_from_url(row['original_url'])))}


def unique_album_installments(conn, ordered_ids, excluded):
    keys = album_installment_keys(conn, set(ordered_ids) | excluded)
    seen = {keys[item_id] for item_id in excluded if item_id in keys}
    unique = []
    for item_id in ordered_ids:
        key = keys.get(item_id)
        if key and key in seen:
            continue
        if key:
            seen.add(key)
        unique.append(item_id)
    return unique


@lru_cache(maxsize=4096)
def _title_features(title, domain):
    title = normalize('NFKC', title or '')
    # An account and a platform-generated ID provide no title content.
    if re.search(r'(?i)^\s*(?:x|twitter)\s+@\w+\s*[·|]\s*\d+\s*$', title):
        return '', '', set(), set(), set(), set()
    segments = [part.strip() for part in _SEPARATORS.split(_strip_translation(title))]
    segments = [part for part in segments if part and not album_context_tag(part.strip(' []()'), domain)
                and not _BARE_TRANSLATION_CREDIT.match(part)]
    clean = ' '.join(_SOURCE_WORDS.sub(' ', _DOMAIN_IN_TITLE.sub(' ', part)) for part in segments)
    for label in _CONTEXT_LABELS:
        if _CJK.search(label):
            clean = re.sub(re.escape(label), ' ', clean, flags=re.I)
    subtype = 'comic' if _COMIC.search(clean.lower()) else 'photo' if _PHOTOGRAPHY.search(clean.lower()) else ''
    lowered = _MAGAZINE_ISSUE.sub(' ', clean).casefold()
    lowered = _TITLE_NOISE.sub(' ', lowered)
    for word in _CONTEXT_LABELS:
        if word in lowered and not _CJK.search(word):
            lowered = re.sub(r'(?<!\w)' + re.escape(word) + r'(?!\w)', ' ', lowered)
    words = {word for word in _LATIN.findall(lowered) if word not in _GENERIC and not album_context_tag(word, domain)}
    phrases = {run[i:i + 4] for run in _CJK.findall(lowered) for i in range(len(run) - 3)}
    standalone = (part.strip(' []()') for part in segments)
    names = {part.casefold() for part in standalone
             if re.fullmatch(r'[A-Z][a-zA-Z]{3,23}', part) and part.casefold() in words and len(segments) > 1}
    activities = {label for label, pattern in _ACTIVITIES.items() if pattern.search(lowered)}
    identity = ' '.join(re.findall(r'[^\W_]+', lowered))
    return identity, subtype, words, phrases, names, activities


def related_album_titles(conn, service, item, scope, domain, excluded, limit):
    anchor, subtype, words, phrases, names, activities = _title_features(item['title'], domain)
    if not (len(words) >= 2 or phrases or names or activities):
        return []
    sql, params = service.membership_query(scope)
    rows = conn.execute(text(f'''SELECT i.id,i.title,i.original_url,i.captured_at
        FROM ({sql}) scoped CROSS JOIN catalog_items i ON i.id=scoped.id
        WHERE i.id NOT IN (SELECT value FROM json_each(:excluded))
        ORDER BY i.captured_at DESC,i.id'''), {**params, 'excluded': json.dumps(sorted(excluded))}).mappings()
    counts = Counter()
    candidates = []
    anchor_ids = set(re.findall(r'\b\d{5,}\b', anchor))
    reserved_keys = set(album_installment_keys(conn, excluded).values())
    for row in rows:
        candidate_domain = site_domain_from_url(row['original_url'])
        key, kind, other_words, other_phrases, other_names, other_activities = _title_features(row['title'], candidate_domain)
        installment = album_installment_key(row['title'], candidate_domain)
        if (not key or key == anchor or installment in reserved_keys or (subtype and kind and subtype != kind)
                or anchor_ids.intersection(re.findall(r'\b\d{5,}\b', key))):
            continue
        same_words = words & other_words
        same_phrases = phrases & other_phrases
        same_names = (names & other_words) | (other_names & words)
        same_activities = activities & other_activities if kind != 'comic' and subtype != 'comic' else set()
        signals = same_words | same_phrases | same_names | same_activities
        counts.update(signals)
        if signals:
            candidates.append((row['id'], installment or key, same_words, same_phrases, same_names, same_activities))
    ranked = []
    for item_id, key, shared_words, shared_phrases, shared_names, shared_activities in candidates:
        rare_names = {word for word in shared_names if counts[word] <= 4}
        rare_words = {word for word in shared_words if counts[word] <= 18}
        rare_phrases = {phrase for phrase in shared_phrases if counts[phrase] <= 8}
        rare_activities = {activity for activity in shared_activities if counts[activity] <= 12}
        if rare_names or len(rare_words) >= 2 or rare_phrases or rare_activities:
            score = (bool(rare_names), bool(rare_phrases), len(rare_words), bool(rare_activities))
            clue = min(rare_names or rare_phrases or rare_activities or rare_words, key=lambda word: (counts[word], word))
            ranked.append((score, key, item_id, clue))
    seen_titles = set()
    matches = []
    for _, key, item_id, clue in sorted(ranked, key=lambda match: match[0], reverse=True):
        if key in seen_titles:
            continue
        seen_titles.add(key)
        matches.append((item_id, clue))
        if len(matches) == limit:
            break
    return matches
