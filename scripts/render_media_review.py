"""Render a local confirmation checklist without changing the Catalog or rules."""
from __future__ import annotations

import argparse
import html
import json
import sys
from collections import defaultdict
from pathlib import Path
from urllib.parse import quote, urlsplit

# Keep direct `python scripts/render_media_review.py` execution available.
if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.flowinone.review_checklist import prepare_items


def _cell(value: str) -> str:
    text = html.escape(value, quote=False).replace('\\', '\\\\')
    for char in ('|', '[', ']', '*', '_', '`'):
        text = text.replace(char, '\\' + char)
    return text.replace('\r\n', '\n').replace('\r', '\n').replace('\n', '<br>')


def _original_link(url: str) -> str:
    try:
        parsed = urlsplit(url)
        valid = (parsed.scheme in {'http', 'https'} and parsed.hostname
                 and parsed.username is None and parsed.password is None
                 and not any(ord(char) < 32 or ord(char) == 127 for char in url))
    except ValueError:
        valid = False
    if not valid:
        return '未提供可安全開啟的 HTTP(S) 原站連結'
    target = quote(url, safe=":/?#[]@!$&'()*+,;=%-._~")
    return f'[開啟原站](<{target}>)'



def render_review(items: list[dict]) -> str:
    prepared = prepare_items(items)
    lines = ['# 媒體分類待確認清單', '', f'共 {len(prepared)} 筆，以 Catalog ID 去重。', '',
             '每筆可確認為「影片」「Album」或「維持網頁」。可回覆例如：`R001=影片，R002=Album，R003=維持網頁`。', '',
             '這份清單只記錄待確認資料；不會自動修改收藏、來源類型或分類規則。原站可用性可能隨時間改變。', '']
    groups = defaultdict(list)
    for item in prepared:
        try:
            host = urlsplit(item['original_url']).hostname or '其他來源'
        except ValueError:
            host = '其他來源'
        groups[host].append(item)
    for host, group in groups.items():
        lines.extend([f'## {_cell(host)}（{len(group)} 筆）', '',
                      '| 編號 | 收藏標題 | 原站 | 不確定的原因 | 你的確認 |',
                      '| --- | --- | --- | --- | --- |'])
        for item in group:
            lines.append(f"| {item['review_id']} | {_cell(item['title'])} | {_original_link(item['original_url'])} | {_cell(item['reason'])} | □ 影片　□ Album　□ 維持網頁 |")
        lines.append('')
    return '\n'.join(lines) + '\n'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input', type=Path, help='Local JSON array with id/title/original_url/reason')
    parser.add_argument('output', type=Path, help='Local Markdown checklist to write')
    args = parser.parse_args()
    items = json.loads(args.input.read_text(encoding='utf-8'))
    if not isinstance(items, list):
        parser.error('Input must be a JSON array')
    document = render_review(items)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(document, encoding='utf-8')
    print(f'已產生待確認清單：{args.output}')


if __name__ == '__main__':
    main()
