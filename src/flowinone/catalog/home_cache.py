"""Read-only web cache access to prepared browse and home data.

JSON, never pickle. Keys include the exact Catalog revision, visibility, query,
preferences and UTC day where applicable. Missing or damaged data is a miss.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from hashlib import sha256
import json
import logging
import zlib

from sqlalchemy import text

_PUBLISH = ContextVar('home_cache_publish', default=False)
_VERSION = 2
MAX_RAW = 32 * 1024 * 1024
# Keep a complete prewarm alongside a preceding revision or visibility scope.
MAX_CACHE_ROWS = 1024
LOGGER = logging.getLogger(__name__)


def is_publishing():
    return _PUBLISH.get()


@contextmanager
def publishing():
    token = _PUBLISH.set(True)
    try:
        yield
    finally:
        _PUBLISH.reset(token)


def key_for(namespace, context):
    raw = json.dumps([_VERSION, namespace, context], sort_keys=True, ensure_ascii=False)
    return sha256(raw.encode()).hexdigest()


def recent_build_days(database, namespace):
    """Find likely day keys for the previous daily cache format."""
    with database.engine.connect() as conn:
        return list(conn.execute(text(
            'SELECT DISTINCT substr(built_at,1,10) AS day FROM home_discovery_cache '
            'WHERE namespace=:namespace ORDER BY day DESC LIMIT 8'
        ), {'namespace': namespace}).scalars())


def load(database, namespace, context):
    try:
        with database.engine.connect() as conn:
            raw = conn.execute(text('SELECT payload FROM home_discovery_cache WHERE cache_key=:key'),
                               {'key': key_for(namespace, context)}).scalar()
        if raw is None:
            return None
        decoder = zlib.decompressobj()
        decoded = decoder.decompress(raw, MAX_RAW + 1)
        if len(decoded) > MAX_RAW or not decoder.eof:
            return None
        return json.loads(decoded)
    except (ValueError, TypeError, zlib.error):
        return None


def store(database, namespace, context, payload):
    if not _PUBLISH.get():
        return
    encoded = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode()
    if len(encoded) > MAX_RAW:
        return
    with database.write_transaction() as conn:
        result = conn.execute(text('''INSERT INTO home_discovery_cache VALUES(:key,:namespace,:payload,:now)
            ON CONFLICT(cache_key) DO UPDATE SET payload=excluded.payload,built_at=excluded.built_at
            WHERE home_discovery_cache.payload IS NOT excluded.payload'''),
            {'key': key_for(namespace, context), 'namespace': namespace,
             'payload': zlib.compress(encoded), 'now': datetime.now(timezone.utc).isoformat()})
        if not result.rowcount:
            return
        # Materialize sizes first so the window sorts metadata instead of
        # spilling the compressed cache payloads into SQLite's temp files.
        conn.execute(text('''WITH sizes AS MATERIALIZED (
            SELECT cache_key,built_at,length(payload) AS size
            FROM home_discovery_cache WHERE (namespace LIKE 'navigator:%')=:navigator
        )
        DELETE FROM home_discovery_cache WHERE cache_key IN (
            SELECT cache_key FROM (
                SELECT cache_key, SUM(size) OVER recent AS bytes,
                    ROW_NUMBER() OVER recent AS n
                FROM sizes
                WINDOW recent AS (ORDER BY built_at DESC,cache_key)
            ) WHERE bytes > :max_bytes OR n > :max_rows)'''),
            {'navigator': namespace.startswith('navigator:'), 'max_rows': MAX_CACHE_ROWS,
             'max_bytes': 16*1024*1024 if namespace.startswith('navigator:') else 64*1024*1024})
