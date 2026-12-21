"""Stable, scoped discovery order over visible works."""
from collections import Counter, defaultdict
from datetime import date
from math import sqrt
from random import Random

from sqlalchemy import text

from .aliases import AliasMap
from .quick_explore import is_explore_tag


def today():
    return date.today().toordinal()


def memberships(conn, mode):
    # Use the same confirmed identities, aliases and field precedence as the
    # directories. No face observations or pending suggestions participate.
    from .directories import _links

    aliases = AliasMap(conn)
    groups = {}
    for kind in ('people', 'series', 'topics', 'studios'):
        for ref, _, item in _links(conn, kind, mode, aliases):
            groups.setdefault(item, set()).add((kind, ref))
    tags = {key: ('tag', aliases.canonical('tag', name))
            for key, name in conn.execute(text("SELECT id,name FROM catalog_tags"))
            if is_explore_tag(name)}
    # Reuse the immutable one-tag plan instead of allocating a set per
    # item in sparsely classified libraries.
    singles = {key: (group,) for key, group in tags.items()}
    for item, key in conn.execute(text("SELECT catalog_item_id,tag_id FROM catalog_item_tags")):
        if key not in tags:
            continue
        existing = groups.get(item)
        if existing is None:
            groups[item] = singles[key]
        else:
            if isinstance(existing, tuple):
                groups[item] = existing = set(existing)
            existing.add(tags[key])
    for item, values in groups.items():
        if isinstance(values, set):
            groups[item] = tuple(sorted(values))
    return groups


def mix(ids, groups, seed):
    rng = Random(seed)
    items = sorted(ids)
    counts = Counter(group for item in items for group in groups.get(item, ()))
    # Constant dimensions (e.g. the artist in their own directory) carry
    # no information. Prefer authored topics over fallback tags.
    labels = {}
    buckets = defaultdict(lambda: defaultdict(list))
    if all(count == len(items) for count in counts.values()):
        rng.shuffle(items)
        return items

    # Items in a series often share the same set of credits and tags.
    plans = {}
    for item in items:
        raw = groups.get(item, ())
        if raw not in plans:
            active = tuple(g for g in raw if counts[g] < len(items))
            if any(kind == 'topics' for kind, _ in active):
                active = tuple(g for g in active if g[0] != 'tag')
            by_kind = defaultdict(list)
            for group in active:
                by_kind[group[0]].append(group)
            primary = next((kind for kind in ('topics', 'tag', 'people', 'series', 'studios')
                            if kind in by_kind), None)
            plans[raw] = (active, by_kind.get(primary, [None]),
                          by_kind.get('people', [None]) if primary != 'people' else [None])
        labels[item], choices, people = plans[raw]
        topic = choices[0] if len(choices) == 1 else rng.choice(choices)
        person = people[0] if len(people) == 1 else rng.choice(people)
        buckets[topic][person].append(item)

    # Merge independent exponential clocks. Each bucket's probability
    # is proportional to the square root of its remaining size.
    def merge(sequences):
        if len(sequences) == 1:
            return next(iter(sequences))
        draws = []
        for sequence in sequences:
            clock = 0
            for index, item in enumerate(sequence):
                clock += rng.expovariate(sqrt(len(sequence) - index))
                draws.append((clock, item))
        return [item for _, item in sorted(draws)]

    topics = []
    for people in buckets.values():
        for works in people.values():
            rng.shuffle(works)
        topics.append(merge(people.values()))
    pending = merge(topics)
    pending.reverse()
    result = []
    used = Counter()
    previous = ()
    while pending:
        if len(result) % 24 == 0:
            used.clear()
        # Bounded lookahead keeps sparse libraries linear after sorting.
        best = None
        prior = None
        for offset in range(min(64, len(pending))):
            current = labels[pending[-1 - offset]]
            if current == prior:
                continue
            prior = current
            penalty = 0
            for group in current:
                kind = group[0]
                if kind in ('people', 'series'):
                    penalty += 8 * used[group]
                elif kind in ('topics', 'tag'):
                    penalty += max(0, used[group] - 3)
                if group in previous:
                    penalty += 2
            if best is None or penalty < best[0]:
                best = penalty, offset
            if not penalty:
                break
        item = pending.pop(-1 - best[1])
        result.append(item)
        previous = labels[item]
        for group in previous:
            used[group] += 1
    return result
