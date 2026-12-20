"""Built-in Collection definitions over the existing Catalog, without copied items.

These are explicit topic rules, not a whole-library NSFW/General classifier. A typed
browse target keeps membership independent from the user's search and filters.
"""

from dataclasses import dataclass
import re

from .bookmark_archive import origin_archive_sql


@dataclass(frozen=True)
class Collection:
    key: str
    label: str
    mode: str
    description: str
    terms: tuple[str, ...]
    default_media: str = "page"
    cover: str = 'collection_career.svg'
    rules: dict | None = None


CAREER = Collection(
    key="career", label="履歷與求職", mode="general",
    description="找履歷範例、求職建議與面試準備，接著開啟資源閱讀。",
    terms=("履歷", "履历", "簡歷", "简历", "求職", "求职", "面試", "面试",
           "轉職", "转职", "resume", "résumé", "curriculum vitae", "cover letter",
           "job search", "job hunting", "job application", "job interview", "interview preparation",
           "cv template", "cv example", "cv writing"),
)
ALL_COLLECTIONS = (
    Collection('general-all', '日常與學習', 'general', '瀏覽這個模式中的全部收藏。', (), '', 'collection_general.svg'),
    Collection('nsfw-all', 'NSFW 收藏', 'nsfw', '在 NSFW 模式中瀏覽影片、圖集與網頁。', (), '', 'collection_nsfw.svg'),
    Collection('music-all', '音樂收藏', 'music', '找到音樂、播放清單與相關資源。', (), '', 'collection_music.svg'),
)
COLLECTIONS = {entry.key: entry for entry in (*ALL_COLLECTIONS, CAREER)}


def get_collection(key: str, database=None) -> Collection:
    if key.startswith('dir-'):
        from .directories import definition
        if database is None:
            from src.flowinone.web.database import request_database
            database = request_database()
        return definition(database, key)
    if key in COLLECTIONS:
        return COLLECTIONS[key]
    if key.startswith('auto-'):
        from .collection_candidates import CollectionCandidateService
        from .home_preferences import HomePreferenceService
        if database is None:
            from src.flowinone.web.database import request_database
            database = request_database()
        try:
            return HomePreferenceService(database).snapshot(key)
        except LookupError:
            return CollectionCandidateService(database).get(key)
    if key.startswith('custom-'):
        from .smart_collections import SmartCollectionService
        if database is None:
            from src.flowinone.web.database import request_database
            database = request_database()
        return SmartCollectionService(database).get(key)
    if key.startswith('topic-'):
        from .topic_collections import TopicCollectionService
        if database is None:
            from src.flowinone.web.database import request_database
            database = request_database()
        return TopicCollectionService(database).get(key)
    if key.startswith('series-'):
        from .series import SeriesService
        if database is None:
            from src.flowinone.web.database import request_database
            database = request_database()
        return SeriesService(database).get_collection(key)
    raise LookupError("找不到這個 Collection。")


def all_collections(database):
    from .smart_collections import SmartCollectionService
    from .topic_collections import TopicCollectionService
    return [*COLLECTIONS.values(), *SmartCollectionService(database).list(), *TopicCollectionService(database).list()]


def collection_predicate(key: str, *, sources, eagle_allowed: bool, archive="active", database=None):
    """Return membership SQL before counting/paging; all bindings are parameters.

    Chinese terms match substrings; Latin terms require word boundaries so
    'resume' does not admit 'resumed'. Folder matches use selected, active
    origins only. Bare 'CV' is intentionally ambiguous and is not a rule.
    """
    if key.startswith('dir-'):
        import json
        from .directories import resolve
        try:
            row = resolve(database, key, tuple(s for s in sources if s != 'eagle' or eagle_allowed))
        except LookupError:
            return '0=1', {}
        return 'i.id IN (SELECT value FROM json_each(:directory_ids))', {'directory_ids': json.dumps(list(row['members']))}
    if key.startswith('topic-'):
        return ('''EXISTS (SELECT 1 FROM catalog_topic_collection_items tm
            WHERE tm.collection_id=:topic_collection_id AND tm.catalog_item_id=i.id
              AND tm.matched=1 AND tm.excluded=0)''', {'topic_collection_id': key})
    if key.startswith('series-'):
        return ("i.id IN (SELECT catalog_item_id FROM catalog_series_members WHERE series_id=:series_id)",
                {'series_id': key})
    try:
        collection = get_collection(key, database)
    except LookupError:
        return "0=1", {}
    if collection.rules is not None:
        from .smart_collections import SmartCollectionService
        return SmartCollectionService(database).predicate(collection, sources=sources, eagle_allowed=eagle_allowed, archive=archive)
    if not collection.terms:
        return '1=1', {}
    selected = [source for source in sources if source != "eagle" or eagle_allowed]
    if not selected:
        return "0=1", {}
    # SQLAlchemy's SQLite engine registers REGEXP on each connection. One
    # cached regular expression avoids checking every term in a JSON subquery
    # for every item in a large library, without adding another search index.
    alternatives = [re.escape(term) if not term[0].isascii()
                    else r'(?<![a-z])' + re.escape(term) + r'(?![a-z])'
                    for term in collection.terms]
    params = {"collection_pattern": '(?i)(?:' + '|'.join(alternatives) + ')'}
    params.update({f"collection_source_{index}": source for index, source in enumerate(selected)})
    placeholders = ",".join(f":collection_source_{index}" for index in range(len(selected)))

    def matches(expression):
        return f"({expression}) REGEXP :collection_pattern"

    item_match = matches("COALESCE(i.title,'') || ' ' || COALESCE(i.description,'')")
    tag_match = matches("ct.normalized_name")
    folder_match = matches("COALESCE(json_extract(co.metadata_json,'$.folder_path'),'') || ' ' || COALESCE(co.source_path,'')")
    return f"""({item_match}
        OR EXISTS (SELECT 1 FROM catalog_item_tags cit JOIN catalog_tags ct ON ct.id=cit.tag_id
                   WHERE cit.catalog_item_id=i.id AND {tag_match})
        OR EXISTS (SELECT 1 FROM catalog_origins co WHERE co.catalog_item_id=i.id AND co.stale=0
                   AND co.source_kind IN ({placeholders}) AND {origin_archive_sql('co', archive)}
                   AND json_valid(co.metadata_json) AND {folder_match}))""", params
