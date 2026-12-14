"""Review saved evidence; manual decisions belong to existing Catalog items."""
from __future__ import annotations

import math
from hashlib import sha256
from urllib.parse import urlsplit

from sqlalchemy import text

from src.flowinone.resource_library.models import new_id, utc_now_text
from .inventory import display_time, safe_link

DECISIONS = {'video': '影片', 'album': 'Album', 'page': '維持網頁'}
NATIVE_TYPES = {'video', 'image', 'album', 'comic', 'manga', 'image_gallery'}
STATUSES = {'pending': '待確認', 'saved': '已確認', 'all': '全部'}
PAGE_SIZE = 25


class MediaReviewChanged(ValueError):
    pass


def original_link(value):
    link = safe_link(value)
    if not link:
        return None
    parsed = urlsplit(link)
    if parsed.scheme in {'http', 'https'} and parsed.hostname and parsed.username is None and parsed.password is None:
        return link
    return None


def editable(row):
    return (not row['is_deleted'] and row['item_type'].lower() not in NATIVE_TYPES
            and row['original_url'] == row['review_url'])


BASE = '''FROM catalog_media_reviews r JOIN catalog_items i ON i.id=r.catalog_item_id'''
SELECT = '''SELECT r.catalog_item_id,r.review_key,r.reason,r.decision,r.revision,r.created_at,r.updated_at,
    r.original_url review_url,i.original_url,i.title,i.item_type,i.is_deleted'''


class MediaReviewService:
    def __init__(self, database):
        self.database = database

    @property
    def draft_scope(self):
        """Keep browser drafts separate when this host uses another database."""
        return sha256(str(self.database.path).encode()).hexdigest()[:20]

    def import_items(self, items):
        """Validate the whole local checklist before an idempotent import."""
        from src.flowinone.review_checklist import prepare_items
        if not isinstance(items, list) or not 1 <= len(items) <= 10000:
            raise ValueError('請提供 1 至 10000 筆待確認項目。')
        prepared = prepare_items(items)
        now, added, refreshed = utc_now_text(), 0, 0
        with self.database.write_transaction() as conn:
            conn.exec_driver_sql('BEGIN IMMEDIATE')
            references = set(conn.execute(text('SELECT review_key FROM catalog_media_reviews')).scalars())
            next_reference = max((int(key[1:]) for key in references if key.startswith('R') and key[1:].isdigit()), default=0)+1
            for item in prepared:
                row = conn.execute(text('SELECT title,original_url,item_type,is_deleted FROM catalog_items WHERE id=:id'), item).mappings().first()
                if (not row or row['is_deleted'] or row['item_type'].lower() in NATIVE_TYPES
                        or row['original_url'] != item['original_url'] or row['title'] != item['title']):
                    raise ValueError('清單與目前收藏不符，請重新核對標題、網址及來源類型；本次匯入未套用。')
                old = conn.execute(text('SELECT * FROM catalog_media_reviews WHERE catalog_item_id=:id'), item).mappings().first()
                if old and old['decision'] is not None:
                    if old['original_url'] != item['original_url']:
                        raise ValueError('已確認的收藏網址已變更，請先核對原有決定；本次匯入未套用。')
                    continue
                if old and old['original_url'] == item['original_url'] and old['reason'] == item['reason']:
                    continue
                if old is None:
                    while item['review_id'] in references:
                        item['review_id'] = f'R{next_reference:03d}'
                        next_reference += 1
                    references.add(item['review_id'])
                conn.execute(text('''INSERT INTO catalog_media_reviews
                    (catalog_item_id,review_key,original_url,reason,revision,created_at,updated_at)
                    VALUES(:id,:review_id,:original_url,:reason,:revision,:now,:now)
                    ON CONFLICT(catalog_item_id) DO UPDATE SET original_url=excluded.original_url,
                    reason=excluded.reason,revision=excluded.revision,updated_at=excluded.updated_at'''),
                    {**item, 'revision': new_id(), 'now': now})
                added += int(old is None)
                refreshed += int(old is not None)
        return {'added': added, 'refreshed': refreshed, 'unchanged': len(prepared)-added-refreshed}

    def page(self, *, status='pending', q='', page=1):
        if status not in STATUSES or not isinstance(page, int) or page < 1:
            raise ValueError('請選擇有效的確認狀態與頁碼。')
        q = str(q).strip()[:300]
        conditions, params = ['i.is_deleted=0'], {'q': q}
        if status != 'all':
            conditions.append('r.decision IS NULL' if status == 'pending' else 'r.decision IS NOT NULL')
        if q:
            conditions.append('''(instr(lower(i.title),lower(:q))>0 OR instr(lower(i.original_url),lower(:q))>0
                OR instr(lower(r.reason),lower(:q))>0 OR instr(lower(r.review_key),lower(:q))>0)''')
        where = ' AND '.join(conditions)
        with self.database.engine.connect() as conn:
            conn.exec_driver_sql('BEGIN')
            counts = dict(conn.execute(text('''SELECT COUNT(*) total,
                COALESCE(SUM(r.decision IS NULL),0) pending,
                COALESCE(SUM(r.decision IS NOT NULL),0) saved ''' + BASE + ' WHERE i.is_deleted=0')).mappings().one())
            total = conn.execute(text('SELECT COUNT(*) ' + BASE + ' WHERE ' + where), params).scalar_one()
            pages = max(1, math.ceil(total/PAGE_SIZE))
            page = min(page, pages)
            rows = conn.execute(text(SELECT + ' ' + BASE + ' WHERE ' + where + '''
                ORDER BY r.review_key,i.id LIMIT :limit OFFSET :offset'''),
                {**params, 'limit': PAGE_SIZE, 'offset': (page-1)*PAGE_SIZE}).mappings().all()
        items = []
        for row in rows:
            item = dict(row)
            item.update(editable=editable(item), link=original_link(item['original_url']),
                        updated_display=display_time(item['updated_at']))
            item['host'] = urlsplit(item['link']).hostname if item['link'] else '無可用原站連結'
            items.append(item)
        return dict(items=items, counts=counts, total=total, status=status, q=q, page=page, pages=pages,
                    start=(page-1)*PAGE_SIZE+1 if total else 0, end=min(page*PAGE_SIZE,total), draft_scope=self.draft_scope)

    def save(self, item_id, decision, revision):
        return self.save_many([{'id': item_id, 'decision': decision, 'revision': revision}])[0]

    def save_many(self, selections):
        """Share single-item validation and commit a page's decisions atomically."""
        if len(selections) > PAGE_SIZE:
            raise ValueError(f'一次最多儲存 {PAGE_SIZE} 筆本頁選擇。')
        if not selections:
            return []
        ids = [item['id'] for item in selections]
        if len(set(ids)) != len(ids):
            raise ValueError('同一筆收藏不能重複提交。')
        if any(item['decision'] not in DECISIONS for item in selections):
            raise ValueError('請選擇影片、Album 或維持網頁後儲存。')
        titles = []
        with self.database.write_transaction() as conn:
            conn.exec_driver_sql('BEGIN IMMEDIATE')
            for item in selections:
                row = conn.execute(text(SELECT + ' ' + BASE + ' WHERE i.id=:id'), item).mappings().first()
                if row is None:
                    raise LookupError('找不到這筆待確認收藏。')
                if not editable(row):
                    raise MediaReviewChanged('收藏已移除，或網址／來源類型已變更；本次未儲存，請重新核對清單。')
                if not item['revision'] or item['revision'] != row['revision']:
                    raise MediaReviewChanged('確認已在其他頁面更新；本次未儲存任何項目，請核對最新結果後再儲存。')
                titles.append(row['title'])
            for item in selections:
                conn.execute(text('''UPDATE catalog_media_reviews SET decision=:decision,revision=:revision,
                    updated_at=:now WHERE catalog_item_id=:id'''),
                    {**item, 'revision': new_id(), 'now': utc_now_text()})
            from .browse import CatalogService
            CatalogService.mark_browse_data_changed(self.database, connection=conn)
        return titles
