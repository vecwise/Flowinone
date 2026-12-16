"""Compare the two production rankers on the same sampled anchors."""

import csv
import math
import random
from collections import Counter
from time import perf_counter

from sqlalchemy import text

from .album_detail import related_context
from .aliases import normalized
from .browse import CatalogService
from .presentation import visible_items
from .query import CATALOG_SOURCES, CatalogQuery
from .recommendation_tags import ALBUM_RANKING, ALBUM_TAGS_ONLY, BASELINE, WEIGHTED_TAGS
from .series import series_navigation
from .video_recommendations import related_videos


def _sample(service, media, count, randomizer):
    groups = []
    with service.database.engine.connect() as conn:
        for mode in ('general', 'nsfw', 'music'):
            scope = CatalogQuery.create(channel=media, mode=mode, sources=CATALOG_SOURCES)
            sql, params = service.membership_query(scope)
            ids = conn.execute(text(f'SELECT id FROM ({sql}) ORDER BY id'), params).scalars().all()
            randomizer.shuffle(ids)
            groups.append((scope, ids))
    chosen = []
    while len(chosen) < count and any(ids for _, ids in groups):
        for scope, ids in groups:
            if ids and len(chosen) < count:
                chosen.append((scope, ids.pop()))
    return chosen


def _field(item, key):
    field = item['classification']['fields'].get(key, {})
    return {normalized(value) for value in field.get('values', ())} if not field.get('conflict') else set()


def _metadata_grade(anchor, candidate):
    people = _field(anchor, 'people') & _field(candidate, 'people')
    topics = _field(anchor, 'topics') & _field(candidate, 'topics')
    return 2 if people and topics else int(bool(people or topics))


def _dcg(grades):
    return sum((2 ** grade - 1) / math.log2(rank + 1) for rank, grade in enumerate(grades[:4], start=1))


def _average(values):
    return round(sum(values) / len(values), 4) if values else None


def _p95(values):
    return round(sorted(values)[math.ceil(.95 * len(values)) - 1], 1) if values else None


def compare_top_four(database, *, samples, seed, review_sheet=None, judgments=None):
    # Use the stored, synced origins. The offline sample does not depend on a running Eagle API.
    service = CatalogService(database, eagle_allowed=True)
    randomizer = random.Random(seed)
    manual = None
    if judgments is not None:
        with judgments.open(encoding='utf-8-sig', newline='') as source:
            manual = {(row['anchor_id'], row['candidate_id']): int(row['grade'])
                      for row in csv.DictReader(source) if row['grade'].strip()}
        if any(grade not in {0, 1, 2} for grade in manual.values()):
            raise ValueError('相關性分數使用 0、1 或 2。')
    report, review = {}, []
    for media in ('video', 'album'):
        names = (BASELINE, WEIGHTED_TAGS) if media == 'video' else (WEIGHTED_TAGS, ALBUM_TAGS_ONLY, ALBUM_RANKING)
        anchors = _sample(service, media, samples, randomizer)
        rows = {name: {'sizes': [], 'ms': [], 'ndcg': [], 'positive_cards': []} for name in names}
        changed = top_changed = 0
        overlap, coverage = [], {name: set() for name in names}
        fully_judged = 0
        for index, (scope, item_id) in enumerate(anchors):
            full_item = service.get(item_id)
            series = series_navigation(service, item_id, scope) if media == 'video' else None
            series_ids = tuple(entry['id'] for entry in series['entries']) if series else ()
            top = {}
            for name in (names if index % 2 == 0 else names[::-1]):
                start = perf_counter()
                if media == 'video':
                    cards = visible_items(service, {'items': related_videos(
                        service, full_item, scope, series_ids=series_ids, ranking=name)}, scope)
                else:
                    cards = related_context(service, full_item, scope, None, None, ranking=name)['related']
                rows[name]['ms'].append((perf_counter() - start) * 1000)
                top[name] = cards[:4]
            ids = {name: [card['id'] for card in cards] for name, cards in top.items()}
            first, second = (ids[name] for name in names[-2:])
            changed += first != second
            top_changed += first[:1] != second[:1]
            overlap.append(len(set(first) & set(second)))
            universe = {card['id']: card for cards in top.values() for card in cards}
            if review_sheet is not None:
                shuffled = sorted(universe)
                random.Random(f'{seed}:{item_id}').shuffle(shuffled)
                review.extend((media, scope.mode, item_id, full_item['title'],
                               candidate, universe[candidate]['title'], '') for candidate in shuffled)
            if manual is None:
                grades = {key: _metadata_grade(full_item, candidate) for key, candidate in universe.items()}
            else:
                grades = {key: manual[(item_id, key)] for key in universe if (item_id, key) in manual}
            fully_judged += bool(universe) and len(grades) == len(universe)
            ideal = _dcg(sorted(grades.values(), reverse=True)) if len(grades) == len(universe) else 0
            for name in names:
                coverage[name].update(ids[name])
                rows[name]['sizes'].append(len(ids[name]))
                if ideal:
                    ranking_grades = [grades[key] for key in ids[name]]
                    rows[name]['ndcg'].append(_dcg(ranking_grades) / ideal)
                    rows[name]['positive_cards'].append(sum(grade > 0 for grade in ranking_grades))
        report[media] = {
            'anchors': len(anchors),
            'modes': dict(Counter(scope.mode for scope, _ in anchors)),
            'changed_order_or_items': changed,
            'changed_first_item': top_changed,
            'mean_common_top4': _average(overlap),
            'fully_judged_anchors': fully_judged,
            'anchors_with_positive_label': len(rows[names[0]]['ndcg']),
            **{name: {
                'mean_cards': _average(stats['sizes']),
                'unique_cards': len(coverage[name]),
                'p95_ms': _p95(stats['ms']),
                'ndcg_at_4': _average(stats['ndcg']),
                'mean_labeled_positive_cards': _average(stats['positive_cards']),
            } for name, stats in rows.items()},
        }
    if review_sheet is not None:
        with review_sheet.open('x', encoding='utf-8', newline='') as target:
            writer = csv.writer(target)
            writer.writerow(('media', 'mode', 'anchor_id', 'anchor_title', 'candidate_id', 'candidate_title', 'grade'))
            # Imported titles can be interpreted as spreadsheet formulas.
            writer.writerows(tuple("'" + part if part.lstrip().startswith(('=', '+', '-', '@')) else part
                                   for part in row) for row in review)
    return {'seed': seed, 'labels': 'human' if manual is not None else 'shared_people_or_topics_proxy', **report}
