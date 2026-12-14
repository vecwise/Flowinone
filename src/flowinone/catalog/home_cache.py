"""Read-only web cache access; only the dedicated warm worker publishes data.

JSON, never pickle. Keys include the exact Catalog revision, visibility, query,
preferences and UTC day where applicable. Missing or damaged data is a miss.
"""
from contextlib import contextmanager
from contextvars import ContextVar
from hashlib import sha256
import json
import logging
import zlib

from sqlalchemy import text
from src.flowinone.resource_library.models import utc_now_text

_PUBLISH = ContextVar('home_cache_publish', default=False)
_VERSION = 2
MAX_RAW = 32 * 1024 * 1024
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
        conn.execute(text('''INSERT INTO home_discovery_cache VALUES(:key,:namespace,:payload,:now)
            ON CONFLICT(cache_key) DO UPDATE SET payload=excluded.payload,built_at=excluded.built_at'''),
            {'key': key_for(namespace, context), 'namespace': namespace,
             'payload': zlib.compress(encoded), 'now': utc_now_text()})
        # Bound total disk usage, including obsolete revisions and source sets.
        conn.execute(text('''DELETE FROM home_discovery_cache WHERE cache_key IN (
            SELECT cache_key FROM (
                SELECT cache_key, SUM(length(payload)) OVER (ORDER BY built_at DESC,cache_key) bytes,
                    ROW_NUMBER() OVER (ORDER BY built_at DESC,cache_key) n FROM home_discovery_cache
            ) WHERE bytes > 67108864 OR n > 512)'''))
