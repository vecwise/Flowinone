"""Build a revision-scoped bookmark index and rank fresh matches on demand."""

from collections import defaultdict
from dataclasses import dataclass
import math
import re
from unicodedata import normalize
from urllib.parse import parse_qs, unquote, urlsplit

from sqlalchemy import text

from src.flowinone.bookmarks.auto_tags import AUTO_TAG_SOURCE, FOLDER_TAG_PREFIX

from .aliases import AliasMap
from .bookmark_archive import origin_archive_sql
from .query import CatalogQuery
from .recommendation_tag_roles import ORGANIZATION_TAGS as _GENERIC_TAGS, SITE_LABELS as _SITE_LABELS
from .site_domains import site_domain_from_url
from .video_recommendations import _title_series
from .web_metrics import website_target

BOOKMARK_RELATED_LIMIT = 15

_STOP_WORDS = set(
    'the a an for from with of in on out and are you not this those that is how to at by new official episode '
    'video full film movie clip images photo pictures page website online watch download free youtube twitter x '
    'github facebook reddit instagram tiktok bookmarks news preview reviews review info part series version www '
    'com http https mp4 html src live test'.split()
)
_CJK = re.compile(r'[\u3041-\u30ff\u3400-\u9fff\U00020000-\U000323af]+')
_WORD = re.compile(r'[^\W_]+')
_SITE_SUFFIX = re.compile(
    r'\s*(?:[|｜–—]|\s-\s)\s*(?:youtube|github|reddit|twitter|x|bilibili|facebook|'
    r'pinterest|instagram|tiktok|維基百科|wikipedia|伊莉討論區)(?:\s*[\w.]+)?\s*$', re.I
)
_CODE_HOSTS = {'github.com', 'gitlab.com', 'codeberg.org', 'bitbucket.org'}
_NON_PROJECT_ACCOUNTS = {
    'topics', 'orgs', 'search', 'features', 'marketplace', 'explore', 'collections', 'sponsors',
    'settings', 'issues', 'pulls', 'users', 'login', 'trending', 'site', 'about', 'new',
    'notifications', 'codespaces',
}
_NON_PROJECT_PATHS = {'-', 'repositories', 'followers', 'stars', 'projects'}
_X_HOSTS = {'x.com', 'twitter.com', 'mobile.twitter.com', 'm.twitter.com'}
_YOUTUBE_HOSTS = {'youtube.com', 'm.youtube.com', 'youtu.be'}
_AI_SUBJECTS = {'ai', 'llm', '機器學習', '深度學習', '強化學習', 'pytorch'}
_BROAD_TAGS = {'ai', 'ai 生成作品'}
_REASON_LABELS = {
    'project': '同一專案或系列', 'title': '標題相近', 'tag': '共同標籤',
    'broad': '相關主題',
}


def _label(value):
    return ' '.join(normalize('NFKC', value or '').casefold().split())


def _title_text(value):
    return ' '.join(_SITE_SUFFIX.sub('', normalize('NFKC', value or '')).casefold().split())


def title_terms(title):
    terms = {
        part[start:start + length]
        for part in _CJK.findall(title)
        for length in (2, 3)
        for start in range(len(part) - length + 1)
    }
    terms.update(
        word for word in _WORD.findall(_CJK.sub(' ', title))
        if len(word) >= 3 and not word.isdecimal() and word not in _STOP_WORDS
    )
    return terms


def _search_title(title, host):
    parts = re.split(r'\s+[-–—]\s+|\s*\|\s*', _title_text(title))
    brands = _SITE_LABELS | ({host, host.split('.')[0]} if host else set())
    while len(parts) > 1 and parts[-1].strip() in brands:
        parts.pop()
    return _title_text(' '.join(parts))


def _projects(title, host, url):
    try:
        parsed = urlsplit(url)
    except ValueError:
        return set()
    parts = [unquote(part).casefold() for part in parsed.path.split('/') if part]
    projects = set()
    if host in _CODE_HOSTS and len(parts) >= 2:
        owner, repo = parts[0], parts[1].removesuffix('.git')
        if owner not in _NON_PROJECT_ACCOUNTS and not owner.startswith('-') and repo and repo not in _NON_PROJECT_PATHS:
            projects.add(('project', host, f'{owner}/{repo}'))
    if host.endswith('.readthedocs.io') and len(parts) >= 2:
        projects.add(('docs', host, host.split('.')[0]))
    if host.endswith('.github.io') and len(parts) >= 2 and '.' not in parts[0]:
        projects.add(('docs', host, parts[0]))
    if host == 'developer.mozilla.org' and 'docs' in parts:
        path = parts[parts.index('docs') + 1:]
        if len(path) >= 3 and path[:2] in (['web', 'api'], ['web', 'css']):
            projects.add(('docs', host, '/'.join(path[:3])))
    if host == 'docs.python.org' and 'library' in parts:
        index = parts.index('library') + 1
        if index < len(parts):
            projects.add(('docs', host, parts[index].split('.')[0]))
    if host in _YOUTUBE_HOSTS:
        playlist = parse_qs(parsed.query).get('list', [''])[0]
        if len(playlist) > 12 and re.fullmatch(r'[\w-]+', playlist) and not playlist.startswith(('RD', 'UU')):
            projects.add(('series', 'youtube', playlist))
    series = _title_series(title)
    if len(series) >= 5 and len(title_terms(_title_text(series))) >= 2:
        projects.add(('series', 'title', series))
    return projects


def _work_key(url, host):
    if not url:
        return ''
    try:
        path = urlsplit(url).path
    except ValueError:
        return ''
    if host in _X_HOSTS and (status := re.search(r'/status(?:es)?/(\d+)(?=/|$)', path)):
        return 'xstatus:' + status[1]
    target = website_target(url)
    return target[0] if target else 'raw:' + url


@dataclass(frozen=True)
class _Signals:
    work: str
    projects: set
    terms: set
    tags: set
    broad: set


@dataclass(frozen=True)
class BookmarkMatch:
    item_id: str
    kind: str
    evidence: str
    similarity: float

    @property
    def reason(self):
        return f'{_REASON_LABELS[self.kind]}：{self.evidence}'[:160]


class BookmarkRecommendationIndex:
    """Index source metadata in memory. Each ranking starts from one anchor."""

    def __init__(self, conn, query):
        items, urls = {}, {}
        from .modes import ModeService, bookmark_membership, folder_pattern
        predicate, params = 'i.browse_mode=:mode', {'mode':query.mode}
        if query.mode == 'music':
            predicate = "i.browse_mode='general' AND " + bookmark_membership()
            params = {'bookmark_group':folder_pattern(ModeService._folders(conn)['music'])}
        for row in conn.execute(text(f"""
            SELECT i.id,i.title,i.original_url,o.original_url AS url
            FROM catalog_origins o CROSS JOIN catalog_items i ON i.id=o.catalog_item_id
            LEFT JOIN item_user_state s ON s.catalog_item_id=i.id
            WHERE o.source_kind='bookmarks' AND o.stale=0 AND {origin_archive_sql('o', query.archive)}
              AND i.is_deleted=0 AND {predicate} AND COALESCE(s.hidden,0)=0
            ORDER BY i.captured_at DESC,i.id,o.last_seen_at DESC,o.id
        """), params):
            items.setdefault(row.id, row)
            if row.url:
                urls.setdefault(row.id, row.url)

        tags = defaultdict(set)
        self.labels = {}
        aliases = AliasMap(conn)
        for item_id, name in conn.execute(text("""
            SELECT it.catalog_item_id,t.name FROM catalog_item_tags it
            CROSS JOIN catalog_tags t ON t.id=it.tag_id WHERE it.source IN (:auto,'user','manual')
            UNION ALL
            SELECT o.catalog_item_id,t.name FROM resource_tags rt
            CROSS JOIN catalog_origins o ON o.source_key=rt.resource_id AND o.source_kind='resources' AND o.stale=0
            JOIN tags t ON t.id=rt.tag_id WHERE rt.source='user'
        """), {'auto': AUTO_TAG_SOURCE}):
            if item_id not in items or _label(name).startswith(FOLDER_TAG_PREFIX):
                continue
            label = aliases.canonical('tag', name)
            key = _label(label)
            if key and key not in _GENERIC_TAGS and not key.startswith(FOLDER_TAG_PREFIX):
                tags[item_id].add(key)
                self.labels.setdefault(key, label)

        self.items, self.recency = {}, {}
        self.by_project, self.by_term = defaultdict(set), defaultdict(set)
        self.by_tag, self.by_broad = defaultdict(set), defaultdict(set)
        for position, item in enumerate(items.values()):
            url = urls.get(item.id, item.original_url or '')
            host = site_domain_from_url(url)
            broad = {'AI 主題'} if tags[item.id] & _AI_SUBJECTS else set()
            if 'ai 生成作品' in tags[item.id]:
                broad.add('AI 生成作品')
            signals = _Signals(
                _work_key(url, host), _projects(item.title, host, url),
                title_terms(_search_title(item.title, host)), tags[item.id] - _BROAD_TAGS,
                broad,
            )
            self.items[item.id] = signals
            self.recency[item.id] = position
            for index, keys in (
                (self.by_project, signals.projects), (self.by_term, signals.terms), (self.by_tag, signals.tags),
                (self.by_broad, signals.broad),
            ):
                for key in keys:
                    index[key].add(item.id)

        maximum_frequency = max(12, int(len(items) * .035))
        weights = {term: math.log((len(items) + 1) / (len(members) + 1))
                   for term, members in self.by_term.items() if len(members) <= maximum_frequency}
        self.term_weights = {term: (weight + 1) ** 2 for term, weight in weights.items()}
        self.norms = {item_id: math.sqrt(sum(self.term_weights.get(term, 0) for term in sorted(signals.terms)))
                      for item_id, signals in self.items.items()}
        self.tag_weights = {tag: math.log((len(items) + 1) / (len(members) + 1))
                            for tag, members in self.by_tag.items()}

    def rank(self, item_id, limit=BOOKMARK_RELATED_LIMIT, *, allowed=None):
        limit = min(limit, BOOKMARK_RELATED_LIMIT)
        anchor = self.items.get(item_id)
        if not anchor:
            return []
        terms = anchor.terms & self.term_weights.keys()
        candidates = set()
        for index, keys in (
            (self.by_project, anchor.projects), (self.by_term, terms), (self.by_tag, anchor.tags),
            (self.by_broad, anchor.broad),
        ):
            for key in keys:
                candidates.update(index[key])
        candidates.discard(item_id)
        if allowed is not None:
            candidates.intersection_update(allowed)

        ranked = []
        for candidate in candidates:
            signals = self.items[candidate]
            if anchor.work and signals.work == anchor.work:
                continue
            projects, shared_terms = anchor.projects & signals.projects, terms & signals.terms
            tags, broad = anchor.tags & signals.tags, anchor.broad & signals.broad
            norm = self.norms[item_id] * self.norms[candidate]
            similarity = sum(self.term_weights[t] for t in sorted(shared_terms)) / norm if norm else 0.0
            close_title = similarity >= .24 and (
                len(shared_terms) >= 2 or (
                    similarity >= .50 and any(len(t) >= 5 and not _CJK.search(t)
                                              and len(self.by_term[t]) <= 30 for t in shared_terms)
                )
            )
            if projects:
                tier, kind, evidence = 5, 'project', ' / '.join(sorted(key[2] for key in projects)[:2])
            elif close_title:
                strongest = sorted(shared_terms, key=lambda t: (-len(t), len(self.by_term[t]), t))
                tier, kind, evidence = 4, 'title', '、'.join(strongest[:3])
            elif tags:
                tier, kind, evidence = 3, 'tag', '、'.join(self.labels[t] for t in sorted(tags))
            elif broad:
                tier, kind, evidence = 1, 'broad', min(broad)
            else:
                continue
            tag_strength = max((self.tag_weights[t] for t in tags), default=0.0)
            order = (tier, len(tags), round(tag_strength, 9), round(similarity, 9), min(broad, default=''),
                     -self.recency[candidate])
            ranked.append((order, BookmarkMatch(candidate, kind, evidence, similarity)))
        ranked.sort(key=lambda result: result[0], reverse=True)

        results, seen = [], {anchor.work}
        for _, match in ranked:
            work = self.items[match.item_id].work
            if work and work in seen:
                continue
            seen.add(work)
            results.append(match)
            if len(results) == limit or match.kind == 'broad':
                break
        return results


def related_bookmarks(catalog, item_id, context, limit):
    base = CatalogQuery(mode=context.mode, sources=('bookmarks',), archive=context.archive)

    def load_index():
        with catalog.database.engine.connect() as conn:
            conn.exec_driver_sql('BEGIN')
            return BookmarkRecommendationIndex(conn, base)

    index = catalog.bookmark_recommendation_index(base, load_index)
    allowed = None
    if context.filter_signature() != base.filter_signature():
        membership, params = catalog.membership_query(context, candidate_ids=index.items)
        with catalog.database.engine.connect() as conn:
            allowed = set(conn.execute(text(membership), params).scalars())
    output = []
    for match in index.rank(item_id, limit, allowed=allowed):
        try:
            item = catalog.get(match.item_id)
        except LookupError:
            continue
        if not item['hidden'] and item['browse_mode'] == ('general' if context.mode == 'music' else context.mode):
            output.append({**item, 'relation_type': 'bookmark_related', 'score': match.similarity,
                           'reason': {'kind': match.kind, 'evidence': match.evidence},
                           'recommendation_reason': match.reason})
    return output
