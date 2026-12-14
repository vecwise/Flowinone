"""Labels that describe where a work came from or how it was filed."""

from functools import lru_cache
import re
from unicodedata import normalize

from src.allinone_core.providers import PROFILE
from .site_domains import normalize_site_domain


SITE_LABELS = {
    'cross validated', 'hackmd', 'medium', 'linkedin', 'notion', '批踢踢實業坊', '知乎', 'google 搜尋', '哔哩哔哩', 'dcard', 'leetcode',
    *PROFILE.get('site_labels', ()),
}
ORGANIZATION_TAGS = {
    'bookmarks bar', '書籤列', '未整理', '好看', '其他書籤', 'other bookmarks',
    *PROFILE.get('organization_tags', ()),
}
ALBUM_SITE_LABELS = SITE_LABELS | {
    'x', 'twitter',
    *PROFILE.get('album_site_labels', ()),
}
ALBUM_ORGANIZATION_TAGS = ORGANIZATION_TAGS | {
    'inbox', 'mobile bookmarks', 'temp', 'unsorted', '下載好', '已下載', '已下载', '已整理', '待下載', '待下载', '待分類', '待整理', '待看', '待观看', '未分類', '準備下載', '看完', '稍後看', '行動裝置書籤',
    *PROFILE.get('album_organization_tags', ()),
}
ALBUM_CONTEXT_PREFIX = re.compile(
    r'^(?:folder|site|source|status|workflow|import|download|queue|downloader-live-qa)\s*[:/-]'
)
_TRANSLATION_CREDIT = re.compile(
    r'[漢汉]化|翻[譯译]|[機机]翻|\bscanlat\w*\b|\btranslated\s+by\b|\btranslation\s+(?:by|team|group)\b',
    re.I,
)


def _label(value):
    return ' '.join(normalize('NFKC', value or '').casefold().split())


@lru_cache(maxsize=4096)
def tag_names_site(label, domain=''):
    label = _label(label)
    if label in ALBUM_SITE_LABELS:
        return True
    if '.' in label and normalize_site_domain(label):
        return True
    parts = (domain or '').split('.')
    brand = parts[-3] if len(parts) >= 3 and parts[-2] in {'com', 'net', 'org', 'co'} else (
        parts[-2] if len(parts) >= 2 else ''
    )
    return bool(brand and re.sub(r'[\s_-]+', '', label) == re.sub(r'[_-]+', '', brand))


def album_context_tag(label, domain=''):
    label = _label(label)
    return bool(label in ALBUM_ORGANIZATION_TAGS or ALBUM_CONTEXT_PREFIX.match(label)
                or tag_names_site(label, domain))


def translation_credit(label):
    return bool(_TRANSLATION_CREDIT.search(_label(label)))
