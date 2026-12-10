"""Crash-safe, Obsidian-friendly file writes.

* ``atomic_write_text`` writes to a temp file in the same folder, fsyncs, then
  ``os.replace``-s it over the target, so Obsidian (or a crash) never sees a
  half-written file.
* ``optimistic_update`` re-reads the file just before replacing it; if someone
  (you, in Obsidian) saved in between, it re-applies the change on top of the new
  text instead of clobbering it.
* ``file_lock`` serialises this bundle's own processes (triage job, bot, synth).
"""

from __future__ import annotations

import contextlib
import fcntl
import hashlib
import os
import tempfile
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import TypeVar

T = TypeVar("T")


class ConcurrentEditError(RuntimeError):
    pass


def atomic_write_text(path: Path, text: str, *, mode: int | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    existing_mode = None
    with contextlib.suppress(FileNotFoundError):
        existing_mode = path.stat().st_mode & 0o777
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        os.chmod(tmp, mode if mode is not None else (existing_mode or 0o644))
        os.replace(tmp, path)
        dir_fd = os.open(str(path.parent), os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        raise


@contextlib.contextmanager
def file_lock(lock_dir: Path, target: Path) -> Iterator[None]:
    lock_dir.mkdir(parents=True, exist_ok=True)
    name = hashlib.sha256(str(target.resolve()).encode()).hexdigest()[:16] + ".lock"
    with open(lock_dir / name, "a+") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def read_exact(path: Path) -> str:
    """Read text without newline translation, so CRLF files round-trip byte-for-byte."""
    with open(path, encoding="utf-8", newline="") as fh:
        return fh.read()


def read_text_or(path: Path, default: str) -> str:
    try:
        return read_exact(path)
    except FileNotFoundError:
        return default


def optimistic_update(
    path: Path,
    transform: Callable[[str], tuple[str, T]],
    *,
    lock_dir: Path,
    default: str = "",
    attempts: int = 5,
    before_commit: Callable[[], None] | None = None,
) -> T:
    """Apply ``transform(old_text) -> (new_text, result)`` without losing concurrent edits.

    ``before_commit`` is a test hook that runs between the transform and the final
    re-read, to simulate an Obsidian save landing mid-update.
    """
    with file_lock(lock_dir, path):
        for _ in range(attempts):
            original = read_text_or(path, default)
            new_text, result = transform(original)
            if before_commit is not None:
                before_commit()
            if read_text_or(path, default) != original:
                continue  # edited under us: redo on top of the fresh text
            if new_text != original or not path.exists():
                atomic_write_text(path, new_text)
            return result
    raise ConcurrentEditError(f"{path.name} kept changing; gave up after {attempts} attempts")
