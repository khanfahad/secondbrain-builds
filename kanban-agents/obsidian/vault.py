"""Vault layout and first-time setup from the bundled templates (never overwrites)."""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path

from kanban_core.config import TEMPLATES_DIR

# Folders the research index must never read and the agents must never write.
EXCLUDED_DIRS = frozenset({".obsidian", ".trash", "System", "Kanban"})


@dataclass(frozen=True)
class VaultLayout:
    root: Path
    board_rel: str = "Kanban/Triage.md"

    @property
    def board(self) -> Path:
        return self.root / self.board_rel

    @property
    def system(self) -> Path:
        return self.root / "System"

    @property
    def priority_rules(self) -> Path:
        return self.system / "priority-rules.md"

    @property
    def decision_log(self) -> Path:
        return self.system / "decision-log.md"

    @property
    def voice_profile(self) -> Path:
        return self.system / "voice-profile.md"

    @property
    def response_patterns(self) -> Path:
        return self.system / "response-patterns.md"

    @property
    def v1_dir(self) -> Path:
        return self.system / "v1"

    @property
    def people(self) -> Path:
        return self.root / "People"


def init_vault(layout: VaultLayout, templates_dir: Path = TEMPLATES_DIR) -> list[str]:
    """Copy any missing template files into the vault. Returns the files created."""
    if not layout.root.is_dir():
        raise FileNotFoundError(f"vault folder does not exist: {layout.root}")
    created: list[str] = []
    for src in sorted(templates_dir.rglob("*.md")):
        rel = src.relative_to(templates_dir)
        dest = layout.board if rel.as_posix() == "Kanban/Triage.md" else layout.root / rel
        if dest.exists():
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, dest)
        created.append(str(dest.relative_to(layout.root)))
    return created


def read_optional(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""
