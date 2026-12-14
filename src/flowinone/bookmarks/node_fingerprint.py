"""Stable fingerprints of Chrome's source fields, independent of library bindings."""

from hashlib import sha256
import json


SNAPSHOT_FIELDS = (
    "chrome_id", "date_added", "url", "title", "folder_path", "folder_guids_json",
)


def snapshot_fingerprint(values):
    encoded = json.dumps(tuple(values), ensure_ascii=False, separators=(",", ":"))
    return sha256(encoded.encode("utf-8")).digest()


def record_snapshot_fields(record):
    return (record["chrome_id"], str(record.get("date_added") or ""), record["url"],
            record["title"], record["folder_path"], json.dumps(record.get("folder_guids") or []))
