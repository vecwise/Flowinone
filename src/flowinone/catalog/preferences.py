"""Local, explainable taste ranking learned only from explicit per-mode feedback."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
import hashlib
import json
import re

from sqlalchemy import text

from src.flowinone.identifiers import new_id, utc_now_text
from .mode_compat import HASH_MODES
from .modes import MODES, normalize_mode

ALGORITHM = 'explicit-taste-v1'
VALUES = {'like': 1, 'dislike': -1, 'none': 0}
LABELS = {1: 'like', -1: 'dislike', 0: 'none'}
_STOP = {'h', 'non-h', 'nsfw', 'general', 'non', 'music', 'the', 'and', 'for', 'with', 'from',
         'this', 'that', 'http', 'https', 'www', 'com', 'untitled', 'reference', '未命名'}


class PreferenceChanged(ValueError):
    """A cursor cannot be reused against a different preference profile."""


def features(title, tags):
    """Bounded tags and title terms; CJK bigrams also work without token services."""
    tags = {' '.join(str(tag).casefold().split()) for tag in tags}
    words = set()
    for token in re.findall(r'[a-zA-Z][a-zA-Z0-9]{1,39}|[\u3400-\u9fff]{2,}', str(title or '').casefold()):
        if re.fullmatch(r'[\u3400-\u9fff]+', token):
            words.update(token[n:n + 2] for n in range(min(len(token) - 1, 64)))
        else:
            words.add(token)
    return {'tags': sorted(tags - _STOP - {''})[:64], 'words': sorted(words - _STOP)[:32]}


@lru_cache(maxsize=32)
def _weights(serialized):
    return json.loads(serialized)


def similarity_score(item_id, title, tag_names, serialized):
    """SQLite UDF: integer score, so tied cursor values remain exact."""
    profile = _weights(serialized)
    item = features(title, str(tag_names or '').split('\x1f'))
    return feature_score(profile, item) + profile['feedback'].get(item_id, 0) * 100000


def feature_score(weights, item):
    return round(sum(multiplier * sum(weights[key].get(term, 0) for term in item[key])
                     / max(1, len(item[key])) for key, multiplier in [('tags', 4000), ('words', 1000)]))


@dataclass(frozen=True)
class PreferenceProfile:
    mode: str
    revision: str
    likes: int
    dislikes: int
    weights: dict
    feedback: dict

    @property
    def count(self):
        return self.likes + self.dislikes

    def public(self):
        return {'mode': self.mode, 'revision': self.revision, 'likes': self.likes,
                'dislikes': self.dislikes, 'count': self.count, 'algorithm': ALGORITHM}


def load_profile(conn, mode):
    mode = normalize_mode(mode)
    rows = conn.execute(text('''SELECT f.catalog_item_id,f.value,f.features_json
        FROM catalog_preference_feedback f JOIN catalog_items i ON i.id=f.catalog_item_id
        WHERE f.mode=:mode AND i.is_deleted=0 ORDER BY f.catalog_item_id'''), {'mode': mode}).mappings().all()
    digest = hashlib.sha256(json.dumps([ALGORITHM, HASH_MODES.get(mode, mode), [list(row.values()) for row in rows]], ensure_ascii=False).encode()).hexdigest()[:24]
    weights = {'tags': Counter(), 'words': Counter()}
    for row in rows:
        snapshot = json.loads(row['features_json'])
        for key in weights:
            for term in snapshot[key]:
                weights[key][term] += row['value']
    normalized = {key: {term: value / max(1, len(rows)) for term, value in values.items() if value}
                  for key, values in weights.items()}
    return PreferenceProfile(mode, digest, sum(row['value'] == 1 for row in rows),
                             sum(row['value'] == -1 for row in rows), normalized,
                             {row['catalog_item_id']: row['value'] for row in rows})


def score_plan(profile):
    return '''flowinone_preference_score(i.id,i.title,
        (SELECT GROUP_CONCAT(name,char(31)) FROM (SELECT DISTINCT pt.normalized_name AS name
         FROM catalog_item_tags pit JOIN catalog_tags pt ON pt.id=pit.tag_id
         WHERE pit.catalog_item_id=i.id)),:preference_weights)''', {
            'preference_weights': json.dumps({**profile.weights, 'feedback': profile.feedback}, ensure_ascii=False, sort_keys=True),
        }


def reason(profile, item_features, value):
    if value == 1:
        return '你在這個模式標記了「喜歡這類」'
    if value == -1:
        return '你在這個模式標記了「少看這類」'
    if not profile.count:
        return '尚無偏好回饋，先依最近加入排列'
    score = feature_score(profile.weights, item_features)
    if score == 0:
        return '尚無明確偏好線索，依最近加入排列'
    evidence = []
    for key, positive, negative, multiplier in [('tags', '符合偏好標籤', '包含少看標籤', 4000),
                                     ('words', '符合偏好標題線索', '包含少看標題線索', 1000)]:
        matches = [(term, profile.weights[key].get(term, 0)) for term in item_features[key]]
        matches = sorted((pair for pair in matches if pair[1] and (pair[1] > 0) == (score > 0)), key=lambda pair: (-abs(pair[1]), pair[0]))
        if matches:
            terms = [term for term, weight in matches][:2]
            evidence.append((abs(matches[0][1]) * multiplier / max(1, len(item_features[key])),
                             (positive if score > 0 else negative) + '：' + '、'.join(terms)))
    return max(evidence)[1]


def decorate_feedback(conn, items, mode, *, profile=None, item_features=None):
    if not items or not mode:
        return items
    params = {'preference_mode': mode, **{f'preference_id_{n}': item['id'] for n, item in enumerate(items)}}
    marks = ','.join(':' + key for key in params if key != 'preference_mode')
    values = profile.feedback if profile else dict(conn.execute(text(f'''SELECT catalog_item_id,value FROM catalog_preference_feedback
        WHERE mode=:preference_mode AND catalog_item_id IN ({marks})'''), params).all())
    for item in items:
        value = values.get(item['id'], 0)
        item['preference'] = {'mode': mode, 'value': LABELS[value]}
        if profile:
            item['preference']['reason'] = reason(profile, item_features[item['id']], value)
    return items


class PreferenceService:
    def __init__(self, database):
        self.database = database

    @staticmethod
    def _feedback_rows(conn, mode):
        # Management owns stored feedback, including hidden, moved and removed items.
        return conn.execute(text('''SELECT catalog_item_id,value,features_json,updated_at
            FROM catalog_preference_feedback WHERE mode=:mode ORDER BY catalog_item_id'''),
            {'mode': mode}).mappings().all()

    @staticmethod
    def _management_revision(mode, rows):
        return hashlib.sha256(json.dumps([mode, [list(row.values()) for row in rows]],
                                        ensure_ascii=False).encode()).hexdigest()[:24]

    def feedback_page(self, mode, page=1):
        """Bounded history pages, independent of browse/source cookies and visibility."""
        mode = normalize_mode(mode)
        if not isinstance(page, int) or page < 1:
            raise ValueError('偏好管理頁碼必須是正整數。')
        with self.database.engine.connect() as conn:
            conn.exec_driver_sql('BEGIN')
            rows = self._feedback_rows(conn, mode)
            summaries = {key: {'mode': key, 'label': label, 'likes': 0, 'dislikes': 0, 'count': 0}
                         for key, label in MODES}
            for summary in conn.execute(text('''SELECT mode,SUM(value=1) AS likes,SUM(value=-1) AS dislikes,
                    COUNT(*) AS count FROM catalog_preference_feedback GROUP BY mode''')).mappings():
                summaries[summary['mode']].update(dict(summary))
            summaries[mode].update(likes=sum(row['value'] == 1 for row in rows),
                                   dislikes=sum(row['value'] == -1 for row in rows), count=len(rows))
            pages = max(1, (len(rows) + 49) // 50)
            page = min(page, pages)
            selected = sorted(rows, key=lambda row: (row['updated_at'], row['catalog_item_id']), reverse=True)[(page - 1) * 50:page * 50]
            items = []
            if selected:
                params = {f'id_{n}': row['catalog_item_id'] for n, row in enumerate(selected)}
                titles = {row['id']: row for row in conn.execute(text(f'''SELECT id,title,is_deleted FROM catalog_items
                    WHERE id IN ({','.join(':' + key for key in params)})'''), params).mappings()}
                for row in selected:
                    item = titles[row['catalog_item_id']]
                    items.append({**dict(row), 'title': item['title'], 'is_deleted': bool(item['is_deleted']),
                                  'value': LABELS[row['value']], 'features': json.loads(row['features_json'])})
        return {'mode': mode, 'revision': self._management_revision(mode, rows), 'items': items,
                'summary': summaries[mode], 'summaries': list(summaries.values()),
                'page': page, 'pages': pages, 'total': len(rows)}

    def remove_feedback(self, mode, revision, *, item_id=None):
        """Cancel one stored vote or reset one mode, atomically against the reviewed version."""
        mode = normalize_mode(mode)
        if not re.fullmatch(r'[0-9a-f]{24}', str(revision or '')):
            raise ValueError('缺少偏好版本，請重新整理後再試。')
        with self.database.write_transaction() as conn:
            # Lock before checking the version, including writers in another process.
            conn.exec_driver_sql('BEGIN IMMEDIATE')
            rows = self._feedback_rows(conn, mode)
            if self._management_revision(mode, rows) != revision:
                raise PreferenceChanged('偏好已在其他頁面更新，請檢查最新清單後再操作。')
            selected = [row for row in rows if item_id is None or row['catalog_item_id'] == item_id]
            if item_id is not None and not selected:
                raise LookupError('找不到這個模式的回饋，可能已取消。')
            if selected:
                now = utc_now_text()
                conn.execute(text('''INSERT INTO catalog_events(id,catalog_item_id,event_type,metadata_json,created_at)
                    VALUES(:event,:id,'preference',:metadata,:now)'''), [
                    {'event': new_id(), 'id': row['catalog_item_id'], 'now': now,
                     'metadata': json.dumps({'mode': mode, 'value': 'none', 'previous': LABELS[row['value']],
                                             'action': 'cancel' if item_id else 'mode_reset'})}
                    for row in selected])
                conn.execute(text('DELETE FROM catalog_preference_feedback WHERE mode=:mode'
                                  + (' AND catalog_item_id=:id' if item_id is not None else '')),
                             {'mode': mode, 'id': item_id})
        return len(selected)

    def set_feedback(self, item_id, mode, value, *, context=None):
        from .browse import CatalogService
        from .query import CatalogQuery
        mode = normalize_mode(mode)
        if value not in VALUES:
            raise ValueError('不支援的偏好回饋。')
        context = context or CatalogQuery.create(mode=mode)
        visibility = CatalogQuery.create(mode=mode, sources=context.sources, archive=context.archive, folder=context.folder,
                                         bookmark_group=context.bookmark_group)
        catalog = CatalogService(self.database)
        joins, conditions, params, *_ = catalog._selection_plan(visibility, candidate_ids=(item_id,))
        with self.database.write_transaction() as conn:
            item = conn.execute(text(f"SELECT i.id,i.title FROM catalog_items i {' '.join(joins)} WHERE {' AND '.join(conditions)}"), params).mappings().first()
            if not item:
                raise LookupError('這個項目不在目前模式與來源中。')
            previous = conn.execute(text('''SELECT value FROM catalog_preference_feedback
                WHERE mode=:mode AND catalog_item_id=:id'''), {'mode': mode, 'id': item_id}).scalar() or 0
            number = VALUES[value]
            if previous != number:
                if number:
                    tags = conn.execute(text('''SELECT DISTINCT t.normalized_name FROM catalog_tags t
                        JOIN catalog_item_tags it ON it.tag_id=t.id WHERE it.catalog_item_id=:id'''), {'id': item_id}).scalars()
                    snapshot = json.dumps(features(item['title'], tags), ensure_ascii=False, sort_keys=True)
                    conn.execute(text('''INSERT INTO catalog_preference_feedback VALUES(:mode,:id,:value,:features,:now)
                        ON CONFLICT(mode,catalog_item_id) DO UPDATE SET value=excluded.value,
                        features_json=excluded.features_json,updated_at=excluded.updated_at'''),
                        {'mode': mode, 'id': item_id, 'value': number, 'features': snapshot, 'now': utc_now_text()})
                else:
                    conn.execute(text('DELETE FROM catalog_preference_feedback WHERE mode=:mode AND catalog_item_id=:id'), {'mode': mode, 'id': item_id})
                conn.execute(text('''INSERT INTO catalog_events(id,catalog_item_id,event_type,metadata_json,created_at)
                    VALUES(:event,:id,'preference',:metadata,:now)'''),
                    {'event': new_id(), 'id': item_id, 'metadata': json.dumps({'mode': mode, 'value': value, 'previous': LABELS[previous]}), 'now': utc_now_text()})
            profile = load_profile(conn, mode)
        return {'item_id': item_id, 'mode': mode, 'value': value, 'profile': profile.public()}
