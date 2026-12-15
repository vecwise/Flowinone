"""Shared media paths and interactive first-run configuration."""

import json
import os
import platform
from json import JSONDecodeError
from pathlib import Path
from typing import Dict, Optional

from .paths import PROJECT_ROOT

CONFIG_JSON_PATH = PROJECT_ROOT / "config.json"
DEFAULT_CONFIG: Dict[str, str] = {
    "DB_route_external": "",
    "DB_route_internal": "",
    "CHROME_BOOKMARK_PATH": "",
}


def _detect_chrome_bookmark_path() -> str:
    """Find the live JSON store, including Chrome's account bookmark file."""
    system = platform.system()
    if system == "Windows":
        local_app_data = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~\\AppData\\Local")
        profile = os.path.join(local_app_data, "Google", "Chrome", "User Data", "Default")
    elif system == "Linux":
        profile = os.path.join(os.path.expanduser("~"), ".config", "google-chrome", "Default")
    else:
        profile = os.path.join(os.path.expanduser("~"), "Library", "Application Support", "Google", "Chrome", "Default")
    bookmarks = os.path.join(profile, "Bookmarks")
    account_bookmarks = os.path.join(profile, "AccountBookmarks")
    if not os.path.isfile(bookmarks) and os.path.isfile(account_bookmarks):
        return account_bookmarks
    # Keep the original path when missing so errors identify the expected file.
    # Backups and encrypted stores are not current, readable bookmark sources.
    return bookmarks


def _resolve_chrome_bookmark_path(config: Dict[str, str]) -> str:
    configured = (
        os.environ.get("FLOWINONE_CHROME_BOOKMARK_PATH", "").strip()
        or str(config.get("CHROME_BOOKMARK_PATH") or "").strip()
    )
    if not configured:
        return _detect_chrome_bookmark_path()
    path = Path(configured).expanduser()
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    # An explicit path must never silently fall back to a different source.
    return str(path.resolve())


def _load_config() -> Dict[str, str]:
    """Load config.json without creating or mutating files."""
    if not CONFIG_JSON_PATH.exists():
        return DEFAULT_CONFIG.copy()

    try:
        data = json.loads(CONFIG_JSON_PATH.read_text(encoding="utf-8"))
    except JSONDecodeError as exc:  # pragma: no cover - malformed file should be fixed by user
        raise RuntimeError("config.json 解析失敗，請修正或刪除後重試。") from exc

    if not isinstance(data, dict):
        raise RuntimeError("config.json 格式錯誤，應為 JSON 物件。")

    # Ensure required keys exist.
    for key, value in DEFAULT_CONFIG.items():
        data.setdefault(key, value)
    return data


_CONFIG_DATA = _load_config()
DB_route_external = os.environ.get(
    "FLOWINONE_DB_ROUTE_EXTERNAL", _CONFIG_DATA.get("DB_route_external", "")
)
DB_route_internal = os.environ.get(
    "FLOWINONE_DB_ROUTE_INTERNAL", _CONFIG_DATA.get("DB_route_internal", "")
)


def _update_config_json(external: str, internal: str) -> None:
    """Persist selected directories into config.json."""
    data = _load_config()
    data["DB_route_external"] = os.path.normpath(external)
    data["DB_route_internal"] = os.path.normpath(internal)
    CONFIG_JSON_PATH.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


CHROME_BOOKMARK_PATH = _resolve_chrome_bookmark_path(_CONFIG_DATA)


def _is_valid_directory(path: str) -> bool:
    """Return True when the path points to an existing directory."""
    return bool(path and os.path.isdir(path))


def _prompt_for_directory(title: str, initial: Optional[str] = None) -> str:
    """Open a GUI dialog for directory selection."""
    try:
        import tkinter as tk
        from tkinter import filedialog, messagebox
    except ImportError as exc:  # pragma: no cover - tkinter usually available
        raise RuntimeError("找不到 tkinter，請手動更新 config.json 裡的路徑。") from exc

    root = tk.Tk()
    root.withdraw()

    # Using withdraw keeps the GUI unobtrusive; showinfo gives basic instructions.
    messagebox.showinfo(
        "Flowinone 設定",
        f"請選擇「{title}」資料夾。\n\n選擇完成後會寫回 config.json。",
        parent=root,
    )

    directory = filedialog.askdirectory(
        title=title,
        initialdir=initial or os.path.expanduser("~"),
        mustexist=True,
    )
    root.destroy()

    if not directory:
        raise RuntimeError(f"未選擇「{title}」資料夾，請重新啟動服務並完成設定。")

    return os.path.normpath(directory)


def ensure_db_routes(*, interactive: bool = True) -> None:
    """Make sure DB routes exist, prompting the user once if needed.

    External/internal default to the same place; users can still edit config.json manually
    if they want different locations.
    """
    global DB_route_external, DB_route_internal  # noqa: PLW0603

    external = DB_route_external.strip()
    internal = DB_route_internal.strip()

    if _is_valid_directory(external) and _is_valid_directory(internal):
        return

    if not interactive or os.environ.get("FLOWINONE_HEADLESS", "").lower() in {"1", "true"}:
        raise RuntimeError(
            "DB 路徑尚未完整設定，且目前為 headless 模式。"
            "請直接修改 config.json 或設定環境變數後再啟動。"
        )

    # Prefer whichever side is already valid; otherwise prompt once and share the path.
    selected = external if _is_valid_directory(external) else internal
    if not _is_valid_directory(selected):
        selected = _prompt_for_directory("Media Library")

    DB_route_external = selected
    DB_route_internal = selected

    _update_config_json(DB_route_external, DB_route_internal)


__all__ = [
    "CHROME_BOOKMARK_PATH",
    "CONFIG_JSON_PATH",
    "DB_route_external",
    "DB_route_internal",
    "ensure_db_routes",
]
