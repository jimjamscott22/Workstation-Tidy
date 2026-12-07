from __future__ import annotations

import json
import os
import stat
import tempfile
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import get_args

from .models import Outcome, TidyError

_RESULT_FIELDS: dict[str, type | tuple[type, ...]] = {
    "target_id": str,
    "path": str,
    "outcome": str,
    "reason": str,
    "before_bytes": int,
    "after_bytes": (int, type(None)),
}
_FILESYSTEM_FIELDS: dict[str, type | tuple[type, ...]] = {
    "path": str,
    "before_available_bytes": int,
    "after_available_bytes": (int, type(None)),
    "available_change_bytes": (int, type(None)),
}


def _invalid_history(location: str, expected: str) -> TidyError:
    return TidyError(f"Invalid history format at {location}: expected {expected}")


def _check_fields(
    value: object, location: str, fields: Mapping[str, type | tuple[type, ...]]
) -> dict:
    if not isinstance(value, dict):
        raise _invalid_history(location, "an object")
    for name, expected in fields.items():
        types = expected if isinstance(expected, tuple) else (expected,)
        if name not in value or type(value[name]) not in types:
            description = " or ".join(t.__name__ if t is not type(None) else "null" for t in types)
            raise _invalid_history(f"{location}.{name}", description)
    return value


def _validate_run(value: object, location: str) -> None:
    run = _check_fields(value, location, {"id": str})
    if not run["id"].strip():
        raise _invalid_history(f"{location}.id", "a non-blank string")

    # Legacy records can omit run metadata, but present fields retain their current shapes.
    optional = {
        "started_at": str,
        "finished_at": str,
        "profile": str,
        "status": str,
        "results": list,
        "filesystems": dict,
    }
    _check_fields(run, location, {name: kind for name, kind in optional.items() if name in run})
    if "status" in run and run["status"] not in ("running", "completed", "interrupted"):
        raise _invalid_history(f"{location}.status", "running, completed, or interrupted")

    for index, result_data in enumerate(run.get("results", [])):
        entry = f"{location}.results[{index}]"
        result = _check_fields(result_data, entry, _RESULT_FIELDS)
        if result["outcome"] not in get_args(Outcome):
            raise _invalid_history(f"{entry}.outcome", "a supported cleanup outcome")

    for index, (device, measurement) in enumerate(run.get("filesystems", {}).items()):
        entry = f"{location}.filesystems entry #{index + 1}"
        if not isinstance(device, str) or not device.strip():
            raise _invalid_history(entry, "a non-blank string device key")
        _check_fields(measurement, entry, _FILESYSTEM_FIELDS)


class Store:
    def __init__(self, path: Path):
        self.path = path
        self.file = path / "history.json"

    def read(self) -> list[dict]:
        try:
            try:
                info = self.file.lstat()
            except FileNotFoundError:
                return []
            if stat.S_ISLNK(info.st_mode) or self.path.resolve() != self.path:
                raise TidyError("History paths must not be symlinked")
            if info.st_size > 5 * 1024 * 1024:
                raise TidyError("History file exceeds the supported size")
            data = json.loads(self.file.read_text())
            if not isinstance(data, list):
                raise _invalid_history("history", "a list of runs")
            for index, run in enumerate(data):
                _validate_run(run, f"history[{index}]")
            return data
        except (OSError, ValueError, RecursionError) as exc:
            raise TidyError(f"Cannot read cleanup history: {exc}") from exc

    @contextmanager
    def lock(self) -> Iterator[None]:
        # Imported lazily: fcntl is Unix-only, and importing this module must not crash on
        # other platforms before check_environment() can report "Linux only".
        import fcntl

        self.path.mkdir(parents=True, exist_ok=True, mode=0o700)
        if self.path.resolve() != self.path or self.path.stat().st_uid != os.getuid():
            raise TidyError("State directory must be canonical and owned by the current user")
        fd = os.open(self.path / "cleanup.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise TidyError("Another cleanup is already running") from exc
            self.read()  # Do not start deletion when history cannot be preserved.
            yield
        finally:
            os.close(fd)

    def save(self, run: dict) -> None:
        records = self.read()
        _validate_run(run, "new run")
        records = [r for r in records if r["id"] != run["id"]]
        records.append(run)
        data = json.dumps(records[-50:], indent=2, ensure_ascii=True) + "\n"
        fd, name = tempfile.mkstemp(prefix="history-", suffix=".tmp", dir=self.path)
        try:
            with os.fdopen(fd, "w") as f:
                f.write(data)
                f.flush()
                os.fsync(f.fileno())
            os.replace(name, self.file)
            directory_fd = os.open(self.path, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
        finally:
            if os.path.exists(name):
                os.unlink(name)
