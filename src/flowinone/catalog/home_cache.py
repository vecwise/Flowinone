"""Prepared browse and home data shared by the Web and Worker processes.

JSON, never pickle. Keys include the exact Catalog revision, visibility, query,
preferences and UTC day where applicable. Missing or damaged data is a miss.
"""
from collections import defaultdict
from contextlib import closing, contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from hashlib import sha256
import json
import logging
import os
import sqlite3
import zlib

from sqlalchemy import text

_PUBLISH = ContextVar('home_cache_publish', default=None)
_VISIT = ContextVar('home_cache_visit', default=None)
_VERSION = 4
MAX_RAW = 32 * 1024 * 1024
# Keep a complete prewarm alongside a preceding revision or visibility scope.
MAX_CACHE_ROWS = 1024
PRUNE_BATCH_ROWS = 32
PRUNE_BATCH_BYTES = 4 * 1024 * 1024
LOGGER = logging.getLogger(__name__)

_UPSERT = '''INSERT INTO home_discovery_cache VALUES(:key,:namespace,:payload,:now)
    ON CONFLICT(cache_key) DO UPDATE SET payload=excluded.payload,built_at=excluded.built_at
    WHERE home_discovery_cache.payload IS NOT excluded.payload'''
# The window only needs record sizes. Materializing them first keeps cache
# payloads out of the temp-file sort.
_PRUNE = '''WITH sizes AS MATERIALIZED (
    SELECT cache_key,built_at,length(payload) AS size
    FROM home_discovery_cache WHERE (namespace LIKE 'navigator:%')=:navigator
)
DELETE FROM home_discovery_cache WHERE cache_key IN (
    SELECT cache_key FROM (
        SELECT cache_key, SUM(size) OVER recent AS bytes,
            ROW_NUMBER() OVER recent AS n
        FROM sizes
        WINDOW recent AS (ORDER BY built_at DESC,cache_key)
    ) WHERE bytes > :max_bytes OR n > :max_rows)'''


def is_publishing():
    return _PUBLISH.get() is not None or _VISIT.get() is not None


@contextmanager
def publishing():
    if is_publishing():
        yield
        return
    pending = {}
    token = _PUBLISH.set(pending)
    try:
        yield
    finally:
        _PUBLISH.reset(token)
        for database, navigator in pending:
            with database.write_transaction() as conn:
                _prune(conn, navigator)


@contextmanager
def on_demand():
    """Collect cache misses for a page and publish without waiting for a writer."""
    if is_publishing():
        yield
        return
    records = {}
    token = _VISIT.set(records)
    try:
        yield
        _save_visit(records)
    finally:
        _VISIT.reset(token)


def _save_visit(records):
    batches = defaultdict(list)
    for (database, _key), record in records.items():
        batches[database].append(record)
    for database, batch in batches.items():
        try:
            # These derived rows have no classification inputs. Let SQLite
            # coordinate with the Catalog writer, without blocking the page.
            with closing(sqlite3.connect(database.path, timeout=0)) as conn, conn:
                conn.execute('BEGIN IMMEDIATE')
                if conn.executemany(_UPSERT, batch).rowcount:
                    for navigator in {row['namespace'].startswith('navigator:') for row in batch}:
                        conn.execute(_PRUNE, _prune_limits(navigator))
        except sqlite3.Error:
            LOGGER.debug('Could not publish the visited page cache', exc_info=True)
    records.clear()


def key_for(namespace, context):
    raw = json.dumps([_VERSION, namespace, context], sort_keys=True, ensure_ascii=False)
    return sha256(raw.encode()).hexdigest()


@contextmanager
def build_lock(database, namespace, context):
    """Serialize matching cache builds across Web and Worker without a SQL write lock."""
    stripe = key_for(namespace, context)[0]
    path = database.path.with_name(f'.{database.path.name}.{namespace}-{stripe}.lock')
    with path.open('a+b') as handle:
        if os.name == 'nt':
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        yield


def has(database, namespace, context):
    """Probe a prepared key without reading or decompressing its payload."""
    with database.engine.connect() as conn:
        return conn.execute(text('SELECT 1 FROM home_discovery_cache WHERE cache_key=:key'),
                            {'key': key_for(namespace, context)}).scalar() is not None


def recent_build_days(database, namespace):
    """Find likely day keys for the previous daily cache format."""
    with database.engine.connect() as conn:
        return list(conn.execute(text(
            'SELECT DISTINCT substr(built_at,1,10) AS day FROM home_discovery_cache '
            'WHERE namespace=:namespace ORDER BY day DESC LIMIT 8'
        ), {'namespace': namespace}).scalars())


def load(database, namespace, context):
    try:
        key = key_for(namespace, context)
        records = _VISIT.get()
        record = records.get((database, key)) if records is not None else None
        if record is None:
            with database.engine.connect() as conn:
                raw = conn.execute(text('SELECT payload FROM home_discovery_cache WHERE cache_key=:key'),
                                   {'key': key}).scalar()
        else:
            raw = record['payload']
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
    pending = _PUBLISH.get()
    records = _VISIT.get()
    if pending is None and records is None:
        return
    encoded = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode()
    if len(encoded) > MAX_RAW:
        return
    compressed = zlib.compress(encoded)
    key = key_for(namespace, context)
    record = {'key': key, 'namespace': namespace, 'payload': compressed,
              'now': datetime.now(timezone.utc).isoformat()}
    if records is not None:
        records[database, key] = record
        if sum(len(row['payload']) for row in records.values()) >= PRUNE_BATCH_BYTES:
            _save_visit(records)
        return
    navigator = namespace.startswith('navigator:')
    group = (database, navigator)
    rows, size = pending.get(group, (0, 0))
    rows, size = rows + 1, size + len(compressed)
    prune_now = rows >= PRUNE_BATCH_ROWS or size >= PRUNE_BATCH_BYTES
    with database.write_transaction() as conn:
        result = conn.execute(text(_UPSERT), record)
        if not result.rowcount:
            return
        if prune_now:
            _prune(conn, navigator)
    # Keep entries individually durable and amortize the eviction scan over
    # a bounded group of writes or the end of the current warmup.
    if prune_now:
        pending.pop(group, None)
    else:
        pending[group] = rows, size


def _prune(conn, navigator):
    conn.execute(text(_PRUNE), _prune_limits(navigator))


def _prune_limits(navigator):
    return {'navigator': navigator, 'max_rows': MAX_CACHE_ROWS,
            'max_bytes': (16 if navigator else 64) * 1024 * 1024}
