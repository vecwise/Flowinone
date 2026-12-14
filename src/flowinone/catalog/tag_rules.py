"""Conservative, exact tag aliases for missing Eagle classification fields.

Country tags express the cataloguer's country label, not a nationality or a
verified filming location. Never search prose, site names, or tag substrings.
"""
from __future__ import annotations

import re


COUNTRY_ALIASES = {
    '日本': ('日本', 'japan'),
    '台灣': ('台灣', '臺灣', '台湾', 'taiwan'),
    '中國': ('中國', '中国', 'china'),
    '韓國': ('韓國', '韩国', 'south korea', 'republic of korea'),
    '香港': ('香港', 'hong kong', 'hongkong'),
    '美國': ('美國', '美国', 'united states', 'united states of america', 'usa', 'u.s.a.'),
    '英國': ('英國', '英国', 'united kingdom', 'uk'),
    '俄羅斯': ('俄羅斯', '俄罗斯', 'russia'),
    '法國': ('法國', '法国', 'france'),
    '德國': ('德國', '德国', 'germany'),
    '馬來西亞': ('馬來西亞', '马来西亚', 'malaysia'),
    '新加坡': ('新加坡', 'singapore'),
    '泰國': ('泰國', '泰国', 'thailand'),
    '越南': ('越南', 'vietnam'),
    '菲律賓': ('菲律賓', '菲律宾', 'philippines'),
    '澳洲': ('澳洲', '澳大利亞', '澳大利亚', 'australia'),
    '印尼': ('印尼', '印度尼西亞', '印度尼西亚', 'indonesia'),
    '烏克蘭': ('烏克蘭', '乌克兰', 'ukraine'),
    '印度': ('印度', 'india'),
    '巴西': ('巴西', 'brazil'),
}
CENSORSHIP_ALIASES = {
    '有碼': ('有碼', '有码', 'censored', 'モザイクあり'),
    '無碼': ('無碼', '无码', '無码', '無修正', '无修正', 'uncensored', 'モザイクなし'),
}


def classify_tags(tags):
    """Return only unambiguous aliases; contradictory aliases stay unknown.

    An empty country list blocks album inheritance when known tags contradict
    each other. With no recognized tag we omit the field, allowing inheritance.
    """
    tokens = {' '.join(tag.strip().casefold().split()) for tag in tags if isinstance(tag, str)}
    result = {}
    for key, aliases in [('country', COUNTRY_ALIASES), ('censorship', CENSORSHIP_ALIASES)]:
        matches = [value for value, names in aliases.items() if tokens.intersection(names)]
        if len(matches) == 1:
            result[key] = matches
        elif len(matches) > 1:
            result[key] = ['未知'] if key == 'censorship' else []
    return result


TAG_LABELS = frozenset({
    'tags', 'eagletags', 'categories', 'tagdetails', 'tagdetails.tag',
    'metadata.tags', 'metadata.eagletags', 'metadata.categories',
    'metadata.tagdetails', 'metadata.tagdetails.tag',
    '標籤', '标签',
})


def description_tags(pairs):
    """Read named tag containers only; performer tags and free prose are excluded."""
    result = []
    for label, raw in pairs.items():
        if label.strip().casefold() not in TAG_LABELS:
            continue
        if isinstance(raw, list):
            result.extend(value for value in raw if isinstance(value, str))
        elif isinstance(raw, str):
            result.extend(re.split(r'[,，、;；|]', raw))
    return result
