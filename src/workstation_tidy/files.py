"""Metadata browsing and exact-file selection within scanned targets."""

from __future__ import annotations

import os
import stat
import sys
from collections.abc import Iterable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import replace
from pathlib import Path

from .models import Candidate, EntryKind, FileEntry, Measurement, TidyError
from .safety import validate_identity

THUMBNAIL_DIRS = frozenset({"normal", "large", "x-large", "xx-large", "fail"})


def check_relative(path: Path) -> None:
    if path.anchor or ".." in path.parts:
        raise TidyError(f"Use a path relative to the target without '..': {path}")


@contextmanager
def open_directory(candidate: Candidate, relative: Path) -> Iterator[int]:
    check_relative(relative)
    validate_identity(candidate)
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    with ExitStack() as opened:
        fd = os.open(candidate.target.path, flags)
        opened.callback(os.close, fd)
        info = os.fstat(fd)
        if (info.st_dev, info.st_ino) != candidate.identity:
            raise TidyError("Target identity changed; scan again")
        for part in relative.parts:
            fd = os.open(part, flags, dir_fd=fd)
            opened.callback(os.close, fd)
            child = os.fstat(fd)
            if child.st_dev != info.st_dev or child.st_uid != os.getuid():
                raise TidyError(f"Directory crosses a filesystem or ownership boundary: {relative}")
        yield fd


def file_entry(path: Path, info: os.stat_result, device: int) -> FileEntry:
    reparse = getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
    kind: EntryKind
    if stat.S_ISLNK(info.st_mode) or reparse:
        kind = "link"
    elif info.st_dev != device:
        kind = "mount"
    elif stat.S_ISDIR(info.st_mode):
        kind = "directory"
    elif stat.S_ISREG(info.st_mode):
        kind = "file"
    else:
        kind = "other"
    logical = info.st_size if kind == "file" else 0
    allocated = info.st_blocks * 512 if hasattr(info, "st_blocks") and kind == "file" else logical
    return FileEntry(
        path,
        kind,
        logical,
        allocated,
        info.st_mtime,
        (
            info.st_dev,
            info.st_ino,
            info.st_mode,
            info.st_uid,
            info.st_size,
            info.st_mtime_ns,
            info.st_ctime_ns,
        ),
        info.st_nlink,
    )


def list_entries(candidate: Candidate, relative: Path) -> list[FileEntry]:
    check_relative(relative)
    if sys.platform.startswith("linux"):
        with open_directory(candidate, relative) as fd:
            device = os.fstat(fd).st_dev
            entries = [
                file_entry(relative / name, os.stat(name, dir_fd=fd, follow_symlinks=False), device)
                for name in os.listdir(fd)
            ]
    else:
        validate_identity(candidate)
        directory = candidate.target.path
        device = directory.lstat().st_dev
        for part in relative.parts:
            directory /= part
            if file_entry(Path(part), directory.lstat(), device).kind != "directory":
                raise TidyError(f"Cannot browse this directory: {relative}")
        entries = [file_entry(relative / p.name, p.lstat(), device) for p in directory.iterdir()]
    return sorted(entries, key=lambda entry: (entry.kind != "directory", entry.path.name))


def can_select_files(candidate: Candidate) -> bool:
    return (
        sys.platform.startswith("linux")
        and candidate.eligible
        and candidate.target.kind in {"thumbnails", "imager"}
    )


def is_selectable(candidate: Candidate, entry: FileEntry) -> bool:
    if not can_select_files(candidate) or entry.kind != "file" or entry.links != 1:
        return False
    if candidate.target.kind == "imager":
        return entry.path == Path("lastdownload.cache")
    if not entry.path.parts:
        return False
    bucket, *parts = entry.path.parts
    return (
        bucket in THUMBNAIL_DIRS
        and bool(parts)
        and (len(parts) == 1 or bucket == "fail")
        and entry.path.name.endswith(".png")
    )


def select_files(candidate: Candidate, entries: Iterable[FileEntry]) -> Candidate:
    files = tuple(sorted({entry.path: entry for entry in entries}.values(), key=lambda e: e.path))
    if not files:
        raise TidyError("Select at least one file")
    for entry in files:
        check_relative(entry.path)
        if not is_selectable(candidate, entry):
            raise TidyError(f"Individual cleanup is unavailable for {entry.path}")
    return replace(
        candidate,
        size=Measurement(
            allocated_bytes=sum(entry.allocated_bytes for entry in files),
            logical_bytes=sum(entry.logical_bytes for entry in files),
            files=len(files),
            newest_mtime=max(entry.modified for entry in files),
        ),
        files=files,
    )


def snapshot_files(candidate: Candidate, paths: Iterable[Path]) -> Candidate:
    if not can_select_files(candidate):
        raise TidyError(
            f"Individual cleanup is unavailable for {candidate.target.id}: {candidate.reason}"
        )
    entries = []
    for path in dict.fromkeys(paths):
        check_relative(path)
        if not path.parts:
            raise TidyError("Select a file relative to the target")
        with open_directory(candidate, path.parent) as fd:
            info = os.stat(path.name, dir_fd=fd, follow_symlinks=False)
            entries.append(file_entry(path, info, os.fstat(fd).st_dev))
    return select_files(candidate, entries)


def check_selected_file(candidate: Candidate, entry: FileEntry, fd: int) -> None:
    if not is_selectable(candidate, entry):
        raise TidyError(f"Individual cleanup is unavailable for {entry.path}")
    info = os.stat(entry.path.name, dir_fd=fd, follow_symlinks=False)
    fresh = file_entry(entry.path, info, os.fstat(fd).st_dev)
    if fresh.identity != entry.identity or fresh.links != entry.links or info.st_uid != os.getuid():
        raise TidyError(f"Selected file changed; select it again: {entry.path}")


def check_selected_files(candidate: Candidate) -> None:
    for entry in candidate.files:
        with open_directory(candidate, entry.path.parent) as fd:
            check_selected_file(candidate, entry, fd)


def remaining_files(candidate: Candidate) -> tuple[int, int]:
    count = allocated = 0
    for entry in candidate.files:
        with open_directory(candidate, entry.path.parent) as fd:
            try:
                info = os.stat(entry.path.name, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                continue
            fresh = file_entry(entry.path, info, os.fstat(fd).st_dev)
            count += 1
            if fresh.links == 1:
                allocated += fresh.allocated_bytes
    return count, allocated
