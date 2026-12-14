"""Automatically maintain the four topics validated against the local Catalog."""
from collections import Counter, defaultdict
from dataclasses import dataclass
from math import ceil
import json
import re
from unicodedata import normalize

from sqlalchemy import text

from src.flowinone.resource_library.models import utc_now_text
from .aliases import AliasMap, normalized
from .bookmark_archive import origin_archive_sql
from .browse import CATALOG_BROWSE_CACHE_COMPONENT, CatalogService
from .classification import own_fields
from .collections import Collection
from .query import CatalogQuery
from .recommendation_tags import EXCLUDED_TAG_SOURCES
from .web_metrics import website_target


_REFRESH_COMPONENT = 'topic_collections_v1'


@dataclass(frozen=True)
class TopicRule:
    key: str
    label: str
    reason: str
    tag_groups: tuple[tuple[str, ...], ...]
    title: re.Pattern
    fold_same_title_images: bool = False


TOPICS = (
    TopicRule('topic-bathtub', '浴缸場景', '浴缸標籤與作品標題都指向浴缸場景',
              (('浴缸',),), re.compile('浴缸')),
    TopicRule('topic-outdoors', '戶外與野外場景', '標籤與作品標題都指出戶外或野外場景',
              (('戶外', '户外', '野外'),), re.compile('戶外|户外|野外'), True),
    TopicRule('topic-mirror-selfie', '對鏡自拍', '同時有對鏡與自拍標籤，標題也描述對鏡自拍',
              (('對鏡', '对镜'), ('自拍',)),
              re.compile(r'(?:對鏡|对镜).{0,10}自拍|自拍.{0,10}(?:對鏡|对镜)|(?:鏡子|镜子).{0,8}自拍')),
    TopicRule('topic-sleepwear', '睡衣造型', '睡衣標籤與作品標題都提到睡衣',
              (('睡衣',),), re.compile('睡衣')),
)

_FAMILY_SUFFIX = re.compile(
    r'(?:第\s*[零一二三四五六七八九十百0-9]+\s*[部篇集章節节話话期冊册]|'
    r'(?:(?:episode|ep|part|volume|vol|pt)\.?\s*)?\s*\d{1,3}\s*(?:集|話|话|期|部|篇|冊|册)?)\s*$',
    re.I,
)


def _title_key(title):
    return normalized(normalize('NFKC', title))


def _family(title):
    title = re.sub(r'\[[^\]]*\]\s*$', '', title).strip()
    return re.sub(r'\W+', '', _FAMILY_SUFFIX.sub('', title))


def _entry(row):
    return Collection(row.id, row.label, 'h', row.description, (), '', 'collection_h.svg')


def _revision(conn):
    return conn.execute(text("""SELECT COALESCE(json_extract(metadata_json,'$.catalog_revision'),
        json_extract(metadata_json,'$.revision')) FROM runtime_state WHERE component=:component"""),
        {'component': CATALOG_BROWSE_CACHE_COMPONENT}).scalar() or ''


def _matches(catalog, conn):
    sql, params = catalog.membership_query(CatalogQuery.create(mode='h'))
    rows = {row.id: row for row in conn.execute(text(f"""WITH scoped AS MATERIALIZED ({sql})
        SELECT i.id,i.media_category,i.title,i.original_url,i.content_fingerprint
        FROM scoped s CROSS JOIN catalog_items i ON i.id=s.id
        WHERE i.media_category IN ('video','album','image')"""), params)}
    children = defaultdict(set)
    for parent, member in conn.execute(text('SELECT album_id,member_id FROM catalog_album_members')):
        if parent in rows and rows[parent].media_category == 'album' and member in rows:
            children[parent].add(member)
    folded = set().union(*children.values())
    works = {item: row for item, row in rows.items() if item not in folded}
    titles = {item: _title_key(row.title) for item, row in works.items()}
    title_hits = {rule.key: {item for item, title in titles.items() if rule.title.search(title)} for rule in TOPICS}
    evidence_works = set().union(*title_hits.values())
    evidence_items = evidence_works.union(*(children[item] for item in evidence_works))
    aliases = AliasMap(conn)
    variants = {}
    for rule in TOPICS:
        for group in rule.tag_groups:
            for label in group:
                for alias in aliases.variants('tag', label):
                    variants[alias] = group[0]

    tags = defaultdict(set)
    for item, label in conn.execute(text(f"""SELECT it.catalog_item_id,t.normalized_name
        FROM json_each(:variants) v CROSS JOIN catalog_tags t ON t.normalized_name=v.key
        CROSS JOIN catalog_item_tags it ON it.tag_id=t.id
        WHERE it.source NOT IN {EXCLUDED_TAG_SOURCES} AND COALESCE(it.confidence,1)>=0.65
          AND it.catalog_item_id IN (SELECT value FROM json_each(:items))"""),
        {'variants': json.dumps(variants), 'items': json.dumps(sorted(evidence_items))}):
        tags[item].add(variants[label])
    for item, fields in own_fields(conn, sorted(evidence_works)).items():
        for value in fields.get('topics', {}).get('values', ()):
            if label := variants.get(normalized(value)):
                tags[item].add(label)

    matched = {}
    earlier_work_ids = []
    identities = _work_identities(works, conn)
    for rule in TOPICS:
        required = {group[0] for group in rule.tag_groups}
        unique = {}
        for item in sorted(title_hits[rule.key]):
            pages = children[item]
            supported = required <= tags[item] or (
                pages and sum(required <= tags[page] for page in pages) >= max(2, ceil(len(pages) / 2))
            )
            if supported:
                unique.setdefault(identities[item], item)
        members = set(unique.values())
        if rule.fold_same_title_images:
            other_titles = {titles[item] for item in members if works[item].media_category != 'image'}
            members = {item for item in members if works[item].media_category != 'image' or titles[item] not in other_titles}
        families = Counter(_family(titles[item]) for item in members)
        is_distinct = len(families) >= 3 and max(families.values(), default=0) * 2 <= len(members)
        work_ids = {identities[item] for item in members}
        overlaps = any(len(work_ids & other) / len(work_ids | other) >= .8 for other in earlier_work_ids)
        if work_ids and not overlaps:
            earlier_work_ids.append(work_ids)
        matched[rule.key] = (members if not overlaps else set(), len(members) >= 5 and is_distinct and not overlaps)
    return matched


def _work_identities(works, conn):
    """Use the same exact site identities as recommendation deduplication."""
    parents = {item: item for item in works}
    seen = {}

    def root(item):
        while parents[item] != item:
            parents[item] = parents[parents[item]]
            item = parents[item]
        return item

    def bind(item, kind, key):
        identity = (works[item].media_category, kind, key)
        left, right = sorted((root(item), root(seen.setdefault(identity, item))))
        parents[right] = left

    def bind_url(item, url):
        if works[item].media_category != 'image' and (target := website_target(url)):
            bind(item, 'url', target[0])

    for item, row in works.items():
        if row.content_fingerprint:
            bind(item, 'fingerprint', row.content_fingerprint)
        bind_url(item, row.original_url)
    for item, url in conn.execute(text(f"""SELECT o.catalog_item_id,o.original_url
        FROM json_each(:items) w CROSS JOIN catalog_origins o ON o.catalog_item_id=w.value
        WHERE o.stale=0 AND o.original_url IS NOT NULL AND {origin_archive_sql('o')}"""),
        {'items': json.dumps(sorted(works))}):
        bind_url(item, url)
    return {item: root(item) for item in works}


class TopicCollectionService:
    def __init__(self, database):
        self.database = database

    def list(self):
        with self.database.engine.connect() as conn:
            return [_entry(row) for row in conn.execute(text(
                'SELECT * FROM catalog_topic_collections ORDER BY id'))]

    def get(self, key):
        with self.database.engine.connect() as conn:
            row = conn.execute(text('SELECT * FROM catalog_topic_collections WHERE id=:key'), {'key': key}).first()
        if row is None:
            raise LookupError(key)
        return _entry(row)

    def refresh(self):
        # The index is durable when Eagle is temporarily offline. Read-time visibility still applies.
        catalog = CatalogService(self.database, eagle_allowed=True)
        with self.database.engine.connect() as conn:
            conn.exec_driver_sql('BEGIN')
            revision = _revision(conn)
            prepared = conn.execute(text('SELECT metadata_json FROM runtime_state WHERE component=:component'),
                                    {'component': _REFRESH_COMPONENT}).scalar()
            if prepared == json.dumps(revision):
                return
            results = _matches(catalog, conn)

        with self.database.write_transaction() as conn:
            if _revision(conn) != revision:
                return
            existing = {row.id for row in conn.execute(text('SELECT id FROM catalog_topic_collections'))}
            changed = False
            for rule in TOPICS:
                members, publish = results[rule.key]
                if rule.key not in existing:
                    if not publish:
                        continue
                    conn.execute(text('INSERT INTO catalog_topic_collections VALUES(:key,:label,:reason)'),
                                 {'key': rule.key, 'label': rule.label, 'reason': rule.reason})
                    changed = True
                current = set(conn.execute(text("""SELECT catalog_item_id FROM catalog_topic_collection_items
                    WHERE collection_id=:key AND matched=1"""), {'key': rule.key}).scalars())
                if current == members:
                    continue
                changed = True
                if missing := current - members:
                    conn.execute(text("""UPDATE catalog_topic_collection_items SET matched=0
                        WHERE collection_id=:key AND catalog_item_id IN (SELECT value FROM json_each(:ids))"""),
                        {'key': rule.key, 'ids': json.dumps(sorted(missing))})
                    conn.execute(text("""DELETE FROM catalog_topic_collection_items
                        WHERE collection_id=:key AND matched=0 AND excluded=0"""), {'key': rule.key})
                if added := members - current:
                    conn.execute(text("""INSERT INTO catalog_topic_collection_items(collection_id,catalog_item_id,matched)
                        VALUES(:key,:item,1) ON CONFLICT(collection_id,catalog_item_id) DO UPDATE SET matched=1"""),
                        [{'key': rule.key, 'item': item} for item in sorted(added)])
            if changed:
                catalog.mark_browse_data_changed(self.database, connection=conn)
            conn.execute(text("""INSERT INTO runtime_state(component,heartbeat_at,metadata_json)
                VALUES(:component,:now,:state) ON CONFLICT(component) DO UPDATE SET
                heartbeat_at=excluded.heartbeat_at,metadata_json=excluded.metadata_json"""),
                {'component': _REFRESH_COMPONENT, 'now': utc_now_text(), 'state': json.dumps(_revision(conn))})

    def records(self, key):
        with self.database.engine.connect() as conn:
            return conn.execute(text("""SELECT i.id,i.title,m.matched,m.excluded
                FROM catalog_topic_collection_items m JOIN catalog_items i ON i.id=m.catalog_item_id
                WHERE m.collection_id=:key ORDER BY m.excluded,i.title,i.id"""), {'key': key}).mappings().all()

    def exclude(self, key, item_id, excluded):
        with self.database.write_transaction() as conn:
            result = conn.execute(text("""UPDATE catalog_topic_collection_items SET excluded=:excluded
                WHERE collection_id=:key AND catalog_item_id=:item AND (matched=1 OR excluded=1)"""),
                {'key': key, 'item': item_id, 'excluded': int(excluded)})
            if not result.rowcount:
                raise LookupError(item_id)
            if not excluded:
                conn.execute(text("""DELETE FROM catalog_topic_collection_items
                    WHERE collection_id=:key AND catalog_item_id=:item AND matched=0"""),
                    {'key': key, 'item': item_id})
            # Exclusions affect browse membership but do not require rebuilding evidence.
            was_prepared = conn.execute(text('SELECT metadata_json FROM runtime_state WHERE component=:component'),
                                        {'component': _REFRESH_COMPONENT}).scalar() == json.dumps(_revision(conn))
            CatalogService.mark_browse_data_changed(self.database, connection=conn)
            if was_prepared:
                conn.execute(text('UPDATE runtime_state SET metadata_json=:state WHERE component=:component'),
                             {'component': _REFRESH_COMPONENT, 'state': json.dumps(_revision(conn))})
