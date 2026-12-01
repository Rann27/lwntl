"""
Crash- and race-safe JSON files.

Writing with open(path, "w") truncates the file first, so a reader arriving
mid-write (the UI polling chapters while a translation checkpoints, worse on a
busy disk) sees an empty file and the chapter briefly vanishes. Here the data
goes to a temp file in the same folder and replaces the target in one step:
readers see either the old or the new file, never a half-written one.
"""

import json
import os
import threading
import time
from pathlib import Path
from typing import Any

_RETRIES = 40          # ~2 s in total for os.replace on Windows
_RETRY_DELAY = 0.05
_READ_RETRIES = 4


def write_json(path, data: Any, indent: int = 2) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=indent, ensure_ascii=False)
        for attempt in range(_RETRIES):
            try:
                os.replace(tmp, path)
                return
            except PermissionError:
                # Windows refuses to replace a file another handle has open
                # (a reader, an antivirus scan); it is released in milliseconds.
                if attempt == _RETRIES - 1:
                    raise
                time.sleep(_RETRY_DELAY)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def read_json(path) -> Any:
    """json.load with a short retry, for files a non-atomic writer may still touch."""
    path = Path(path)
    for attempt in range(_READ_RETRIES):
        try:
            # Read and close before parsing: an open handle blocks os.replace on
            # Windows, so a long parse would stall the writer.
            return json.loads(path.read_bytes().decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError, PermissionError):
            if attempt == _READ_RETRIES - 1:
                raise
            time.sleep(_RETRY_DELAY * (attempt + 1))


# ── Cross-process locks ──────────────────────────────────────────────────────
# The app and the MCP server (mcp_server.py) are separate processes writing the
# same JSON files. A thread lock only covers one process, so a read-modify-write
# also holds an OS lock on "<key>.lock" next to the file. Re-entrant per thread:
# mutators that call other mutators of the same file take the OS lock once.

_held = threading.local()
_LOCK_TIMEOUT = 30.0


class _FileLock:
    def __init__(self, path: Path):
        self.path = path
        self.handle = None

    def acquire(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.handle = open(self.path, "a+b")
        deadline = time.time() + _LOCK_TIMEOUT
        while True:
            try:
                if os.name == "nt":
                    import msvcrt
                    self.handle.seek(0)
                    msvcrt.locking(self.handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(self.handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return
            except OSError:
                if time.time() > deadline:
                    self.handle.close()
                    raise TimeoutError(f"File is locked by another process: {self.path.parent}")
                time.sleep(0.05)

    def release(self):
        try:
            if os.name == "nt":
                import msvcrt
                self.handle.seek(0)
                msvcrt.locking(self.handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.handle, fcntl.LOCK_UN)
        finally:
            self.handle.close()


class process_lock:
    """`with process_lock(path_of_json):` — exclusive across processes, re-entrant per thread."""

    def __init__(self, path):
        self.key = str(Path(path).with_name(Path(path).name + ".lock"))

    def __enter__(self):
        held = getattr(_held, "locks", None)
        if held is None:
            held = _held.locks = {}
        entry = held.get(self.key)
        if entry:
            entry[1] += 1
            return self
        lock = _FileLock(Path(self.key))
        lock.acquire()
        held[self.key] = [lock, 1]
        return self

    def __exit__(self, *exc):
        held = _held.locks
        entry = held[self.key]
        entry[1] -= 1
        if entry[1] == 0:
            del held[self.key]
            entry[0].release()
        return False
