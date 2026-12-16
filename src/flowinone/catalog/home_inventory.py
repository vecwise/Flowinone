"""Read-only evidence for Collection discovery, using the Catalog browse scope."""
from collections import Counter
from contextlib import contextmanager
import json
from pathlib import Path
import sqlite3
from urllib.parse import quote

from sqlalchemy import create_engine, event, text

from .browse import CatalogService
from .media import media_category_sql
from .query import CatalogQuery
from src.flowinone.resource_library.database import ResourceDatabase


@contextmanager
def readonly_database(path):
    """SQLite itself rejects mutations, including from future report code."""
    path = Path(path).expanduser().resolve(strict=True)
    database = ResourceDatabase(path, migrate=False)
    database.engine.dispose()
    database.engine = create_engine('sqlite+pysqlite://', creator=lambda: sqlite3.connect(
        'file:' + quote(str(path)) + '?mode=ro', uri=True, check_same_thread=False))
    event.listen(database.engine, 'connect', ResourceDatabase._configure_connection)
    try:
        yield database
    finally:
        database.engine.dispose()


def inventory(database, *, mode='nsfw', sources=('eagle',)):
    catalog = CatalogService(database)
    query = CatalogQuery.create(mode=mode, sources=sources)
    membership, params = catalog.membership_query(query)
    prefix = f'WITH scope AS MATERIALIZED ({membership}) '
    with database.engine.connect() as conn:
        rows = list(conn.execute(text(prefix + f'''SELECT i.id,({media_category_sql(reviewed=True)}) media,
            i.thumbnail_ref FROM catalog_items i JOIN scope s ON s.id=i.id'''), params).mappings())
        ids = {row['id'] for row in rows}
        folded = {member for album, member in conn.execute(text(
            'SELECT album_id,member_id FROM catalog_album_members')) if album in ids and member in ids}
        counts = Counter(row['media'] for row in rows)
        works = Counter(row['media'] for row in rows if row['id'] not in folded)
        tags = [dict(row) for row in conn.execute(text(prefix + '''SELECT t.normalized_name label,
            COUNT(DISTINCT s.id) item_count FROM scope s JOIN catalog_item_tags it ON it.catalog_item_id=s.id
            JOIN catalog_tags t ON t.id=it.tag_id GROUP BY t.id ORDER BY item_count DESC,t.normalized_name LIMIT 80'''), params).mappings()]
        fields = [dict(row) for row in conn.execute(text(prefix + '''SELECT f.field_key,
            COUNT(DISTINCT s.id) item_count FROM scope s JOIN catalog_field_values f ON f.catalog_item_id=s.id
            WHERE f.values_json!='[]' GROUP BY f.field_key'''), params).mappings()]
        people = int(conn.execute(text(prefix + '''SELECT COUNT(DISTINCT p.catalog_item_id)
            FROM item_people p JOIN scope s ON s.id=p.catalog_item_id'''), params).scalar() or 0)
        folders = [dict(row) for row in conn.execute(text(prefix + '''SELECT json_extract(o.metadata_json,'$.folder_id') folder_id,
            i.title,COUNT(DISTINCT am.member_id) members FROM scope s JOIN catalog_items i ON i.id=s.id
            JOIN catalog_origins o ON o.catalog_item_id=i.id AND o.source_kind='eagle' AND o.stale=0
            LEFT JOIN catalog_album_members am ON am.album_id=i.id
            WHERE i.item_type='album' GROUP BY i.id ORDER BY members DESC LIMIT 40'''), params).mappings()]
        snapshot = conn.execute(text("SELECT metadata_json FROM runtime_state WHERE component='eagle_mode_folders'")).scalar()
        snapshot = json.loads(snapshot or '{}')
    return {'version': 1, 'mode': mode, 'sources': list(sources), 'eagle_allowed': catalog._eagle_allowed(),
            'indexed_items_in_browse_scope': len(rows), 'media_items': dict(counts), 'works': dict(works),
            'folded_members': len(folded), 'with_thumbnail_reference': sum(bool(row['thumbnail_ref']) for row in rows),
            'field_coverage': fields, 'linked_people_items': people, 'tags': tags, 'album_samples': folders,
            'eagle_snapshot_folder_count': len(snapshot.get('folders', {}))}
