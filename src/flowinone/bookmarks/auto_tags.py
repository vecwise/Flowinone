"""Local bookmark content labels and namespaced Chrome folder tags."""

from collections import defaultdict
import json
import re
from unicodedata import normalize
from urllib.parse import unquote, urlsplit

from sqlalchemy import text

from src.allinone_core.providers import PROFILE
from src.flowinone.identifiers import new_id, utc_now_text

AUTO_TAG_SOURCE = 'bookmark_auto'
FOLDER_TAG_PREFIX = 'folder:'
_RULES_VERSION = 2

_PHRASES = {
    'AI': 'artificial intelligence|人工智慧|人工智能|generative ai|生成式ai|生成式人工智慧|生成式人工智能|ai',
    'LLM': 'large language model|large language models|大型語言模型|大语言模型|llm|llms|chatgpt|gpt-4|gpt-5|gpt-6|codex|claude code',
    '機器學習': 'machine learning|機器學習|机器学习|scikit learn|sklearn',
    '深度學習': 'deep learning|深度學習|深度学习|neural network|neural networks|神經網路|神經網絡|神经网络',
    '強化學習': 'reinforcement learning|強化學習|强化学习|深度強化學習|dqn|q learning|ppo algorithm|deep q network',
    'PyTorch': 'pytorch',
    'Python': 'python',
    'LeetCode': 'leetcode|力扣',
    'C++': 'c++|cpp|c plus plus|cppreference',
    '前端開發': 'frontend development|front end development|前端開發|前端开发|tailwind css|vitejs|reactjs|react js|vuejs|vue js',
    '音樂': 'music|音樂|音乐|official music video|acoustic version|acoustic ver|piano cover',
    '健身': '健身|重訓|重量訓練|重量训练|workout|workouts|strength training|bodybuilding',
    '求職': '求職|求职|找工作|履歷|履历|面試技巧|job interview|job search|cover letter|curriculum vitae',
    '留學': '出國留學|出国留学|留學花費|留学花费|留學費用|留学费用|留學申請|留学申请|study abroad|studying abroad|graduate admissions|graduate school application|phd application',
    '金融與投資': '投資|投资|金融|理財|理财|個股|資產配置|asset allocation|index funds|stock market|personal finance',
    '行事曆': '行事曆|行事历|google calendar|gcal',
    'ASMR': 'asmr|autonomous sensory meridian response|自發性知覺經絡反應',
    'AI 生成作品': 'ai generated|ai生成|ai 生成|ai繪圖|ai 繪圖|ai绘图|ai 绘图|ai作画|ai作畫|ai繪製|ai绘制',
    **PROFILE.get('phrases', {}),
}
_SPECIFIC_TOPICS = {
    '軟體工程': '軟體工程|軟件工程|软件工程|software engineering',
    '系統設計': '系統設計|系统设计|system design',
    '資料分析': '資料分析|數據分析|数据分析|data analysis|data analytics',
    'SQL': 'sql|postgresql|sqlite|mysql',
    '線性代數': '線性代數|线性代数|linear algebra',
    '傅立葉分析': '傅立葉|傅里葉|傅里叶|傅立叶|fourier transform|fourier series|fourier analysis',
    '肩部訓練': '練肩|练肩|肩部訓練|肩部训练|shoulder workout',
    'Pokémon GO': 'pokémon go|pokemon go',
    '英語口說': '英語口說|英语口语|英文口說|英語口語|道地美語|spoken english|english pronunciation',
    '股票估值': '股票估值|市盈率|市淨率|市净率|stock valuation|p/e ratio',
    **PROFILE.get('topics', {}),
}
_SALARY_INTERVIEW = re.compile(r'面[試试].{0,20}(?:薪水|薪[資资]|工[資资]|談薪|谈薪)|salary negotiation', re.I)
_HOST_TOPICS = {
    'docs.python.org': 'Python', 'pypi.org': 'Python', 'pytorch.org': 'PyTorch', 'docs.pytorch.org': 'PyTorch',
    'leetcode.com': 'LeetCode', 'leetcode.cn': 'LeetCode', 'cppreference.com': 'C++', 'en.cppreference.com': 'C++',
    'open.spotify.com': '音樂', 'music.apple.com': '音樂', 'music.youtube.com': '音樂', 'soundcloud.com': '音樂',
    'calendar.google.com': '行事曆', 'chatgpt.com': 'LLM',
    'react.dev': '前端開發', 'vuejs.org': '前端開發', 'tailwindcss.com': '前端開發',
    'postgresql.org': 'SQL', 'sqlite.org': 'SQL', 'mysql.com': 'SQL', 'dev.mysql.com': 'SQL',
}
_GITHUB_PROJECTS = {
    'pytorch/pytorch': 'PyTorch', 'pytorch/tutorials': 'PyTorch', 'doocs/leetcode': 'LeetCode',
    'scikit-learn/scikit-learn': '機器學習', 'python/cpython': 'Python', 'facebook/react': '前端開發',
    'vuejs/core': '前端開發', 'huggingface/transformers': '深度學習',
}
_AI_SUBJECTS = {'LLM', '機器學習', '深度學習', '強化學習', 'PyTorch'}
_NSFW_ONLY = {'AI 生成作品', *PROFILE.get('nsfw_only', PROFILE.get('h_only', ()))}
_GENERAL_ONLY = {'AI', '留學', '求職', '健身', '面試談薪'} | _SPECIFIC_TOPICS.keys()
_GENERIC_PATH_HOSTS = {
    'youtube.com', 'm.youtube.com', 'youtu.be', 'x.com', 'twitter.com', 'mobile.twitter.com', 'm.twitter.com',
    'reddit.com', 'instagram.com', 'facebook.com', 'pinterest.com', 'threads.com', 'threads.net',
}
_SITE_SUFFIX = re.compile(
    r'\s*(?:[|–—]|\s-\s)\s*(?:youtube|github|reddit|twitter|x|bilibili|facebook|'
    r'pinterest|instagram|tiktok|維基百科|wikipedia|伊莉討論區)(?:\s*[\w.]+)?\s*$', re.I
)
_FIGURATIVE_INVESTMENT = re.compile(r'情感投[資资]|投[資资]感情|投[資资]自己')
_BYLINE = re.compile(r'\s*\|\s*by\s+', re.I)
_COMIC_HOSTS = set(PROFILE.get('comic_hosts', ()))
_LEADING_BRACKETS = re.compile(r'^(?:\s*\[[^\[\]]{1,85}\])+')
_CREDIT = re.compile(r'([^()]{2,55}?)\s*\(\s*([^()]{2,40}?)\s*\)')
_CREDIT_NOISE = re.compile(
    r'pixiv|fantia|fanbox|patreon|dlsite|漢化|汉化|翻[譯译訳]|字幕|同人誌|無修|无码|無碼|'
    r'生肉|熟肉|台版|修正|中文版|中文翻|ai[ -]?(?:生成|作画|繪圖)|版本|合集|單行本|单行本', re.I,
)
_CREDIT_FLAG = re.compile(
    r'(?:c\d+|comitia\s*\d*|DL(?:版)?|digital|english|japanese|chinese|raw|'
    r'[繁簡简日英韩韓]文?|中国翻訳|中文|日本語|東方|原神|\d+[pP])', re.I,
)
_EPISODE = re.compile(r'\s*第\s*[0-9]{1,3}\s*[集話话卷期]|\b(?:vol\.?|part|chapter|ep\.?|episode)\s*[0-9]{1,3}\b', re.I)
_SERIES_FILLER = re.compile(r'^(?:全集|完整版|完整[影視视][片頻频]|未分類|影片|補檔|更新|多集|合集|片段|video|series)\b', re.I)
_NSFW_NAMES = PROFILE.get('creator_names', {})
_NAMED_SERIES = PROFILE.get('named_series', {})


def _plain(value):
    return re.sub(r'[\s_-]+', ' ', normalize('NFKC', value).casefold()).strip()


def _compile_phrases(phrases):
    patterns = []
    for phrase in phrases.split('|'):
        phrase = _plain(phrase)
        literal = re.escape(phrase)
        if phrase.isascii():
            literal = r'(?<![a-z0-9])' + literal + r'(?![a-z0-9])'
        patterns.append(literal)
    return re.compile('|'.join(patterns))


_PATTERNS = {tag: _compile_phrases(phrases) for tag, phrases in (_PHRASES | _SPECIFIC_TOPICS).items()}
_PATTERNS['面試談薪'] = _SALARY_INTERVIEW


def _url_tags(url):
    from src.flowinone.catalog.site_domains import site_domain_from_url

    host = site_domain_from_url(url)
    if not host:
        return
    parts = [unquote(part) for part in urlsplit(url).path.split('/') if part]
    if topic := _HOST_TOPICS.get(host):
        yield topic
    if host == 'github.com' and (topic := _GITHUB_PROJECTS.get('/'.join(parts[:2]).casefold())):
        yield topic
    if host in _GENERIC_PATH_HOSTS:
        return
    path = _plain(' '.join(part for part in parts if not part.startswith('@') and not part.isdecimal() and
                           (len(part) <= 20 or not part.isascii() or any(c in part for c in '-_ +'))))
    for tag, pattern in _PATTERNS.items():
        match = pattern.search(path)
        if match and match[0] not in {'ai', 'cpp'}:
            yield tag


def _credit_name(name):
    return (sum(char.isalpha() for char in name) >= (3 if name.isascii() else 2)
            and not _CREDIT_NOISE.search(name) and not _CREDIT_FLAG.fullmatch(name))


def _comic_credit_tags(brackets, hosts):
    for index, block in enumerate(re.findall(r'\[([^\[\]]+)\]', brackets)):
        block = block.strip()
        if not _credit_name(block):
            continue
        match = _CREDIT.fullmatch(block)
        if match:
            circle, author = (part.strip() for part in match.groups())
            if _credit_name(circle) and _credit_name(author):
                yield f'漫畫署名:{author}'
                if _plain(circle) != _plain(author):
                    yield f'漫畫社團:{circle}'
                return
        # On the configured comic host a leading bare alias occupies the same position as a credit.
        elif index == 0 and PROFILE.get('comic_host') in hosts and re.fullmatch(r'[\w .・･\-]+', block) and len(block) <= 40:
            yield f'漫畫署名:{block}'
            return


def _title_content_tags(title, hosts, mode):
    if mode == 'nsfw':
        for name, pattern in _NSFW_NAMES.items():
            if re.search(pattern, title, re.I):
                yield name
        brackets = _LEADING_BRACKETS.match(title)
        if brackets and hosts & _COMIC_HOSTS:
            yield from _comic_credit_tags(brackets[0], hosts)
        work = title[brackets.end():].strip() if brackets else title
        if episode := _EPISODE.search(work):
            prefix = work[:episode.start()].strip(' -—–|:：#【】「」[]')
            if 5 <= len(prefix) <= 65 and sum(c.isalpha() for c in prefix) >= 5 and not _SERIES_FILLER.search(prefix):
                yield f'系列:{prefix}'
    else:
        for name, pattern in _NAMED_SERIES.items():
            if re.search(pattern, title, re.I):
                yield f'系列:{name}'


def infer_bookmark_tags(titles, urls, *, mode):
    """Return at most three tags, favoring corroboration from distinct fields."""
    from src.flowinone.catalog.site_domains import site_domain_from_url

    hosts = {site_domain_from_url(url) for url in urls}
    evidence = defaultdict(set)
    for value in titles:
        content = _BYLINE.split(_SITE_SUFFIX.sub('', normalize('NFKC', value)), maxsplit=1)[0].strip()
        for tag in _title_content_tags(content, hosts, mode):
            evidence[tag].add('identity')
        title = _plain(content)
        for tag, pattern in _PATTERNS.items():
            match = pattern.search(title)
            if not match:
                continue
            if tag == '金融與投資' and match[0] in {'投資', '投资'} and _FIGURATIVE_INVESTMENT.search(title):
                continue
            evidence[tag].add('title')
    for url in urls:
        for tag in _url_tags(url):
            evidence[tag].add('url')
    excluded = _GENERAL_ONLY if mode == 'nsfw' else _NSFW_ONLY
    if _AI_SUBJECTS.intersection(evidence):
        excluded = excluded | {'AI'}
    return tuple(sorted(
        evidence.keys() - excluded,
        key=lambda tag: ('identity' not in evidence[tag], -len(evidence[tag]), 'title' not in evidence[tag],
                         'url' not in evidence[tag], tag in {'AI', '音樂', '求職'}, tag),
    )[:3])


def refresh_bookmark_tags(conn, item_ids=None, *, backfill_if_needed=False):
    """Reconcile generated folder and content tags inside the source transaction."""
    from src.flowinone.catalog.fts import CatalogSearchIndex
    from src.flowinone.catalog.modes import ModeService
    from src.flowinone.catalog.query import _normalize_tag

    backfill = backfill_if_needed and conn.execute(text("""
        SELECT json_extract(metadata_json,'$.version') FROM runtime_state WHERE component=:source
    """), {'source': AUTO_TAG_SOURCE}).scalar() != _RULES_VERSION
    if backfill:
        item_ids = None
    if item_ids is not None and not item_ids:
        return False

    params = {'items': json.dumps(sorted(item_ids or ())), 'source': AUTO_TAG_SOURCE}
    if item_ids is None:
        scope = """SELECT catalog_item_id AS id FROM catalog_origins WHERE source_kind='bookmarks' AND stale=0
            UNION SELECT o.catalog_item_id FROM resource_origins ro JOIN catalog_origins o
                ON o.source_kind='resources' AND o.source_key=ro.resource_id AND o.stale=0
                WHERE ro.source IN ('chrome_json','chrome_html')
            UNION SELECT catalog_item_id FROM catalog_item_tags WHERE source IN (:source,'folder')"""
    else:
        scope = 'SELECT value AS id FROM json_each(:items)'

    bookmark_inputs = defaultdict(list)
    for row in conn.execute(text(f"""
        WITH scope AS MATERIALIZED ({scope}), active AS MATERIALIZED (
            SELECT o.catalog_item_id AS id, i.browse_mode, o.original_url AS url,
                CASE WHEN json_valid(o.metadata_json)
                     THEN COALESCE(json_extract(o.metadata_json,'$.folder_path'), o.source_path, '')
                     ELSE COALESCE(o.source_path,'') END AS folder,
                COALESCE(NULLIF(b.title,''), NULLIF(CASE WHEN json_valid(o.metadata_json)
                    THEN json_extract(o.metadata_json,'$.bookmark_title') END,''), i.title) AS title
            FROM scope JOIN catalog_items i ON i.id=scope.id AND i.is_deleted=0
            JOIN catalog_origins o ON o.catalog_item_id=i.id AND o.source_kind='bookmarks' AND o.stale=0
            LEFT JOIN bookmark_bindings b ON b.id=CASE WHEN json_valid(o.metadata_json)
                THEN json_extract(o.metadata_json,'$.bookmark_binding_id') END
        )
        SELECT id,browse_mode,url,folder,title FROM active
        UNION ALL
        SELECT i.id,i.browse_mode,o.original_url,ro.folder_path,ro.source_title
        FROM scope JOIN catalog_items i ON i.id=scope.id AND i.is_deleted=0
        JOIN catalog_origins o ON o.catalog_item_id=i.id AND o.source_kind='resources' AND o.stale=0
        JOIN resource_origins ro ON ro.resource_id=o.source_key AND ro.source IN ('chrome_json','chrome_html')
        WHERE i.id NOT IN (SELECT id FROM active)
    """), params):
        bookmark_inputs[row.id].append(row)

    projection_cleanup = set()
    if backfill:
        # Older Resource projections flattened Chrome folder labels into bare
        # tags. Leave a label in place if a Resource also supplies it as content.
        projection_cleanup.update(conn.execute(text("""
            WITH labels AS MATERIALIZED (
                SELECT o.catalog_item_id AS item_id, lower(trim(t.name)) AS name,
                       MAX(rt.source!='chrome_folder') AS has_content
                FROM resource_tags rt JOIN tags t ON t.id=rt.tag_id
                JOIN catalog_origins o ON o.source_kind='resources' AND o.source_key=rt.resource_id AND o.stale=0
                GROUP BY o.catalog_item_id, lower(trim(t.name))
                HAVING MAX(rt.source='chrome_folder')
            )
            DELETE FROM catalog_item_tags AS it WHERE it.source='resource'
                AND EXISTS (SELECT 1 FROM labels l JOIN catalog_tags t ON t.normalized_name=l.name
                            WHERE l.item_id=it.catalog_item_id AND t.id=it.tag_id AND NOT l.has_content)
            RETURNING catalog_item_id
        """)).scalars())

    old = defaultdict(set)
    for item_id, tag_id, source in conn.execute(text(f"""
        WITH scope AS MATERIALIZED ({scope})
        SELECT it.catalog_item_id,it.tag_id,it.source FROM scope
        JOIN catalog_item_tags it ON it.catalog_item_id=scope.id AND it.source IN (:source,'folder')
    """), params):
        old[item_id].add((tag_id, source))

    # Sync may have moved or created a bookmark before modes are published at commit.
    dirty = [item_id for (item_id,) in conn.exec_driver_sql('SELECT item_id FROM catalog_browse_mode_dirty')
             if item_id in bookmark_inputs]
    modes = {}
    if dirty:
        expression, bindings = ModeService.expression(conn)
        modes = dict(conn.execute(text(f"""
            SELECT i.id, ({expression}) FROM json_each(:dirty) ids JOIN catalog_items i ON i.id=ids.value
        """), {**bindings, 'dirty': json.dumps(dirty)}).all())

    desired = {}
    for item_id, records in bookmark_inputs.items():
        content_tags = infer_bookmark_tags(
            {row.title for row in records if row.title}, {row.url for row in records if row.url},
            mode=modes.get(item_id, records[0].browse_mode),
        )
        desired[item_id] = {(tag, AUTO_TAG_SOURCE) for tag in content_tags}
        desired[item_id].update(
            ((FOLDER_TAG_PREFIX + part.strip())[:160], 'folder')
            for row in records for part in (row.folder or '').split(' / ') if part.strip()
        )

    labels = {tag for tags in desired.values() for tag, _ in tags}
    now = utc_now_text()
    tag_ids = dict(conn.execute(text("""
        SELECT normalized_name,id FROM catalog_tags WHERE normalized_name IN (SELECT value FROM json_each(:tags))
    """), {'tags': json.dumps(sorted(_normalize_tag(tag) for tag in labels))}).all())
    missing = []
    for tag in sorted(labels):
        normalized = _normalize_tag(tag)
        if normalized not in tag_ids:
            tag_ids[normalized] = new_id()
            missing.append({'id': tag_ids[normalized], 'label': tag, 'normalized': normalized, 'now': now})
    if missing:
        conn.execute(text("""
            INSERT INTO catalog_tags(id,name,normalized_name,created_at) VALUES(:id,:label,:normalized,:now)
        """), missing)

    search = CatalogSearchIndex(conn)
    changed = bool(projection_cleanup)
    for item_id in old.keys() | desired.keys() | projection_cleanup:
        before = old[item_id]
        after = {(tag_ids[_normalize_tag(tag)], source) for tag, source in desired.get(item_id, ())}
        if before == after and item_id not in projection_cleanup:
            continue
        changed = True
        if before - after:
            conn.execute(text("""
                DELETE FROM catalog_item_tags WHERE catalog_item_id=:id AND source=:source
                AND tag_id=:tag
            """), [{'id': item_id, 'tag': tag, 'source': source} for tag, source in sorted(before - after)])
        if after - before:
            conn.execute(text("""
                INSERT INTO catalog_item_tags(catalog_item_id,tag_id,source,created_at) VALUES(:id,:tag,:source,:now)
            """), [{'id': item_id, 'tag': tag, 'source': source, 'now': now} for tag, source in sorted(after - before)])
        previous = search.get(item_id)
        if previous:
            names = conn.execute(text("""
                SELECT t.name FROM catalog_item_tags it JOIN catalog_tags t ON t.id=it.tag_id
                WHERE it.catalog_item_id=:id ORDER BY it.tag_id,it.source
            """), {'id': item_id}).scalars()
            search.replace(item_id, previous=previous, title=previous['title'], description=previous['description'],
                           tags=' '.join(names), extracted_text=previous['extracted_text'])

    if backfill:
        conn.execute(text("""
            INSERT INTO runtime_state(component,heartbeat_at,metadata_json) VALUES(:source,:now,json_object('version',:version))
            ON CONFLICT(component) DO UPDATE SET heartbeat_at=excluded.heartbeat_at,metadata_json=excluded.metadata_json
        """), {'source': AUTO_TAG_SOURCE, 'now': now, 'version': _RULES_VERSION})
    return changed
