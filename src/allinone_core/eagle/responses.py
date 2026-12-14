"""Response decoding shared by the client, downloaders and maintenance tools."""
from collections.abc import Mapping
from typing import Any


def response_rows(response: Mapping[str, Any], operation: str, *,
                  error_type: type[Exception] = RuntimeError,
                  allow_flat: bool = False) -> list[dict[str, Any]]:
    if response.get("status") != "success":
        raise error_type(f"{operation} failed: {response.get('message') or response.get('data') or 'unknown error'}")
    data = response.get("data")
    rows = data.get("data") if isinstance(data, Mapping) else data if allow_flat else None
    if not isinstance(rows, list):
        raise error_type(f"{operation} returned an unexpected response")
    return [dict(row) for row in rows if isinstance(row, Mapping)]


def library_path(response: Mapping[str, Any], expected: str = "", *,
                 error_type: type[Exception] = RuntimeError,
                 message: str = "Eagle 資料庫已變更或未連線；請開啟任務原定資料庫再重試") -> str:
    data = response.get("data")
    actual = (data.get("libraryPath") or data.get("path")) if isinstance(data, Mapping) else None
    if response.get("status") != "success" or not actual or (expected and actual != expected):
        raise error_type(message)
    return str(actual)
