"""Intake sources.

* ``JsonDropSource`` (works today): any tool can drop ``*.json`` files shaped like
  ``InboxItem`` into ``INBOX_DIR``. After triage a file moves to ``processed/``;
  clinical items move into the private clinical-hold folder instead, never the vault.
* ``MacuseMailSource``: stub for reading Apple Mail via macuse. The macuse command
  syntax has to be confirmed on the Mac mini (Day-1 item), so it stays disabled
  until ``MACUSE_MAIL_LIST_ARGS`` is set.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from pydantic import ValidationError

from kanban_core.models import InboxItem
from kanban_core.state import ensure_private_dir

log = logging.getLogger("kanban_agents.intake")


class IntakeSource(Protocol):
    def fetch(self) -> list[InboxItem]: ...

    def done(self, item: InboxItem, *, clinical: bool) -> None: ...


@dataclass
class JsonDropSource:
    inbox_dir: Path
    clinical_hold_dir: Path

    def __post_init__(self) -> None:
        self._paths: dict[str, Path] = {}

    def fetch(self) -> list[InboxItem]:
        items: list[InboxItem] = []
        if not self.inbox_dir.is_dir():
            return items
        for path in sorted(self.inbox_dir.glob("*.json")):
            try:
                item = InboxItem.model_validate(json.loads(path.read_text(encoding="utf-8")))
            except (OSError, json.JSONDecodeError, ValidationError):
                log.warning("skipping unreadable inbox file %s", path.name)
                continue
            self._paths[item.ref] = path
            items.append(item)
        return items

    def done(self, item: InboxItem, *, clinical: bool) -> None:
        path = self._paths.pop(item.ref, None)
        if path is None or not path.exists():
            return
        if clinical:
            dest_dir = ensure_private_dir(self.clinical_hold_dir / "raw")
            dest = dest_dir / f"{item.ref}.json"
            shutil.move(str(path), dest)
            os.chmod(dest, 0o600)
        else:
            dest_dir = self.inbox_dir / "processed"
            dest_dir.mkdir(exist_ok=True)
            shutil.move(str(path), dest_dir / path.name)


@dataclass
class MacuseMailSource:
    """Stub. Expects the configured command to print a JSON list of InboxItem-shaped
    objects for unread/flagged mail. Read-only; never marks or moves mail."""

    macuse_bin: str
    list_args: list[str]

    def fetch(self) -> list[InboxItem]:
        if not self.macuse_bin or not self.list_args:
            return []
        out = subprocess.run(
            [self.macuse_bin, *self.list_args],
            check=True,
            capture_output=True,
            text=True,
            timeout=120,
        ).stdout
        items = []
        for raw in json.loads(out or "[]"):
            try:
                items.append(InboxItem.model_validate({**raw, "source": "mail"}))
            except ValidationError:
                continue
        return items

    def done(self, item: InboxItem, *, clinical: bool) -> None:
        return None
