"""Storage-independent identifiers and timestamps shared by all sources."""

import uuid
from datetime import datetime, timezone


def utc_now_text() -> str:
    """Return an ISO-8601 UTC timestamp with second precision."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def new_id() -> str:
    """Return an opaque stable identifier suitable for SQLite text keys."""
    return uuid.uuid4().hex
