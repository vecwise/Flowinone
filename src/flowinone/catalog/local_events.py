"""macOS directory-tree notifications without directory snapshots."""

from __future__ import annotations

import ctypes as C
import json
import os
import stat
from functools import lru_cache
from pathlib import Path

from src.flowinone.paths import data_dir, item_database_path, thumbnail_cache_database_path
from src.flowinone.resource_library.settings import get_resource_settings


# CoreServices FSEvents.h stream and event flags.
_WATCH_ROOT = 0x0004
_FILE_EVENTS = 0x0010
_SINCE_NOW = (1 << 64) - 1
_MUST_SCAN = 0x0001
_DROPPED = 0x0002 | 0x0004
_IDS_WRAPPED = 0x0008
_ROOT_CHANGED = 0x0020
_ENTRY_CHANGED = 0x0100 | 0x0200 | 0x0800  # create, remove, rename
_ITEM_MODIFIED = 0x1000
_ITEM_IS_DIR = 0x20000

_P = C.c_void_p
_FLAGS = C.c_uint32
_EVENT_ID = C.c_uint64
_CALLBACK = C.CFUNCTYPE(
    None, _P, _P, C.c_size_t, C.POINTER(C.c_char_p), C.POINTER(_FLAGS), C.POINTER(_EVENT_ID),
)


class _UUIDBytes(C.Structure):
    _fields_ = [("value", C.c_ubyte * 16)]


@lru_cache(maxsize=1)
def _frameworks():
    cf = C.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    fs = C.CDLL("/System/Library/Frameworks/CoreServices.framework/CoreServices")
    declarations = [
        (cf, "CFStringCreateWithFileSystemRepresentation", _P, (_P, C.c_char_p)),
        (cf, "CFArrayCreate", _P, (_P, C.POINTER(_P), C.c_long, _P)),
        (cf, "CFRelease", None, (_P,)),
        (cf, "CFRunLoopGetCurrent", _P, ()),
        (cf, "CFRunLoopRunInMode", C.c_int32, (_P, C.c_double, C.c_ubyte)),
        (cf, "CFUUIDGetUUIDBytes", _UUIDBytes, (_P,)),
        (fs, "FSEventsGetCurrentEventId", _EVENT_ID, ()),
        (fs, "FSEventsCopyUUIDForDevice", _P, (C.c_int32,)),
        (fs, "FSEventStreamCreate", _P, (_P, _CALLBACK, _P, _P, _EVENT_ID, C.c_double, _FLAGS)),
        (fs, "FSEventStreamScheduleWithRunLoop", None, (_P, _P, _P)),
        (fs, "FSEventStreamStart", C.c_ubyte, (_P,)),
        (fs, "FSEventStreamStop", None, (_P,)),
        (fs, "FSEventStreamInvalidate", None, (_P,)),
        (fs, "FSEventStreamRelease", None, (_P,)),
    ]
    for library, name, restype, argtypes in declarations:
        function = getattr(library, name)
        function.restype, function.argtypes = restype, argtypes
    return cf, fs


def _volume_uuid(device: int, cf, fs) -> str | None:
    uuid = fs.FSEventsCopyUUIDForDevice(device)
    if not uuid:
        return None
    try:
        return bytes(cf.CFUUIDGetUUIDBytes(uuid).value).hex()
    finally:
        cf.CFRelease(uuid)


class _Stream:
    """Own a native stream and its callback on the watcher thread."""

    def __init__(self, root: Path, since: int, on_event):
        self.cf, self.fs = _frameworks()
        self.mode = _P.in_dll(self.cf, "kCFRunLoopDefaultMode").value

        @_CALLBACK
        def callback(_stream, _info, count, paths, flags, ids):
            for index in range(count):
                on_event(os.fsdecode(paths[index] or b""), flags[index], ids[index])

        self.callback = callback
        name = self.cf.CFStringCreateWithFileSystemRepresentation(None, os.fsencode(root))
        if not name:
            raise OSError("Cannot encode the FSEvents root")
        try:
            array_callbacks = C.addressof(_P.in_dll(self.cf, "kCFTypeArrayCallBacks"))
            paths = self.cf.CFArrayCreate(None, (_P * 1)(name), 1, array_callbacks)
            if not paths:
                raise OSError("Cannot allocate the FSEvents path list")
            try:
                self.stream = self.fs.FSEventStreamCreate(
                    None, self.callback, None, paths, since, 0.25, _WATCH_ROOT | _FILE_EVENTS,
                )
            finally:
                self.cf.CFRelease(paths)
        finally:
            self.cf.CFRelease(name)
        if not self.stream:
            raise OSError("Cannot create the macOS FSEvents stream")
        self.fs.FSEventStreamScheduleWithRunLoop(self.stream, self.cf.CFRunLoopGetCurrent(), self.mode)
        if not self.fs.FSEventStreamStart(self.stream):
            self.fs.FSEventStreamInvalidate(self.stream)
            self.fs.FSEventStreamRelease(self.stream)
            raise OSError("Cannot start the macOS FSEvents stream")

    def wait(self, seconds: float) -> None:
        self.cf.CFRunLoopRunInMode(self.mode, seconds, True)

    def close(self) -> None:
        self.fs.FSEventStreamStop(self.stream)
        self.fs.FSEventStreamInvalidate(self.stream)
        self.fs.FSEventStreamRelease(self.stream)


class MacLocalEvents:
    """Keep the last relevant event ID as the Local source signature."""

    prefix = "fsevents:"

    def __init__(self, root: str, database_path: Path):
        self.root = Path(os.path.abspath(Path(root).expanduser())) if root else None
        self.stream: _Stream | None = None
        self.changed = False
        self.interrupted = False
        self.watch_root: Path | None = None
        self.root_stat = None
        settings = get_resource_settings()
        data = data_dir()
        self.ignored_dirs = (data / "thumbnails", data / "backups", settings.content_dir)
        databases = (database_path, item_database_path(), thumbnail_cache_database_path())
        self.ignored_files = {str(path) + suffix for path in databases for suffix in ("", "-wal", "-shm", "-journal")}
        self.identity = None
        self.cursor = 0
        self.epoch = 0
        self.paths: dict[str, bool] = {}
        self.reconcile_all = False

    def acknowledge(self) -> None:
        self.paths.clear()
        self.reconcile_all = False

    def _record(self, path: str, flags: int, event_id: int) -> None:
        if flags & (_ROOT_CHANGED | _IDS_WRAPPED):
            self.interrupted = self.changed = True
            return
        if event_id and event_id < self.cursor:
            return
        event_path = Path(path)
        if flags & _DROPPED or (flags & _MUST_SCAN and (
            event_path == self.watch_root or not event_path.is_relative_to(self.watch_root)
        )):
            self.cursor = max(self.cursor, event_id)
            self.epoch += 1
            self.reconcile_all = True
            self.paths.clear()
            self.changed = True
            return
        directory = bool(flags & _ITEM_IS_DIR)
        if not event_id or not (
            flags & (_ENTRY_CHANGED | _MUST_SCAN) or (flags & _ITEM_MODIFIED and not directory)
        ):
            return
        if not event_path.is_relative_to(self.watch_root):
            return
        relative = event_path.relative_to(self.watch_root)
        if not relative.parts or any(part.startswith(".") for part in relative.parts):
            return
        if path in self.ignored_files or any(
            event_path.is_relative_to(directory) for directory in self.ignored_dirs if directory != self.watch_root
        ):
            return
        self.cursor = event_id
        if not self.reconcile_all:
            relative_name = relative.as_posix()
            self.paths[relative_name] = self.paths.get(relative_name, False) or directory or bool(flags & _MUST_SCAN)
        self.changed = True

    def signature(self, previous: str, *, check_root: bool) -> str | None:
        if self.stream is None or self.interrupted or check_root:
            try:
                root = self.root.resolve(strict=True) if self.root else None
                info = root.stat() if root else None
            except OSError:
                root = info = None
            if info is None or not stat.S_ISDIR(info.st_mode):
                self.close()
                return None
            root_stat = (str(root), info.st_dev, info.st_ino)
            if self.stream is None or self.interrupted or self.root_stat != root_stat:
                cf, fs = _frameworks()
                volume = _volume_uuid(info.st_dev, cf, fs)
                identity = [str(root), volume or info.st_dev, info.st_ino]
                try:
                    old_root, event_id, epoch = json.loads(previous.removeprefix(self.prefix))
                    event_id, epoch = int(event_id), int(epoch)
                except (TypeError, ValueError):
                    old_root, event_id, epoch = None, 0, 0
                current = fs.FSEventsGetCurrentEventId()
                resume = not self.interrupted and old_root == identity and 0 <= event_id <= current
                self.close()
                self.watch_root = root
                self.root_stat = root_stat
                self.identity = identity
                self.cursor = event_id if resume else current
                self.epoch = epoch + (old_root is not None and not resume)
                if old_root is not None and not resume:
                    self.reconcile_all = True
                    self.paths.clear()
                if old_root is not None and not volume:
                    self.reconcile_all = True
                    self.paths.clear()
                    self.epoch += 1
                self.stream = _Stream(root, self.cursor if volume else _SINCE_NOW, self._record)
                self.interrupted = False
        self.changed = False
        return self.prefix + json.dumps([self.identity, self.cursor, self.epoch], separators=(",", ":"))

    def close(self) -> None:
        if self.stream:
            self.stream.close()
            self.stream = None
        self.changed = False
