"""``System/decision-log.md``: append-only record of every override and rejection.

Each entry is a small heading plus a fenced ``yaml decision`` block. The writer only
ever appends, and refuses to write if the existing text would change.
"""

from __future__ import annotations

import re
from datetime import datetime
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field

from kanban_core.models import Source, Tier
from obsidian.atomic import optimistic_update, read_exact

ENTRY_RE = re.compile(r"^```yaml decision[ \t]*\r?\n(.*?)^```[ \t]*$", re.DOTALL | re.MULTILINE)

REASON_PRESETS: dict[str, str] = {
    "sender": "Sender matters more/less than the rule thinks",
    "deadline": "Deadline is closer/further than it looks",
    "stakes": "Stakes are higher/lower than it looks",
    "delegate": "Not mine: delegate or ignore",
    "handled": "Already handled",
    "other": "Other (typed reason)",
}


class DecisionEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    timestamp: datetime
    proposal_id: str
    item_ref: str
    source: Source
    sender: str = Field(default="", max_length=120)
    sender_domain: str | None = None
    subject: str = Field(default="", max_length=160)
    rule_id: str | None = None
    proposed_tier: Tier
    final_tier: Tier | None = None
    action: Literal["override", "reject"]
    reason_code: str | None = None
    reason_text: str | None = Field(default=None, max_length=500)


class AppendOnlyViolation(RuntimeError):
    pass


def format_entry(entry: DecisionEntry) -> str:
    body = yaml.safe_dump(entry.model_dump(mode="json"), sort_keys=False, allow_unicode=True)
    head = f"### {entry.timestamp.strftime('%Y-%m-%d %H:%M')} · {entry.action} · {entry.item_ref}"
    return f"\n{head}\n\n```yaml decision\n{body}```\n"


def parse_entries(text: str) -> list[DecisionEntry]:
    out: list[DecisionEntry] = []
    for m in ENTRY_RE.finditer(text):
        data = yaml.safe_load(m.group(1))
        if isinstance(data, dict):
            out.append(DecisionEntry.model_validate(data))
    return out


class DecisionLog:
    def __init__(self, path: Path, lock_dir: Path) -> None:
        self.path = path
        self.lock_dir = lock_dir

    def append(self, entry: DecisionEntry) -> None:
        addition = format_entry(entry)

        def transform(old: str) -> tuple[str, None]:
            if not old:
                raise AppendOnlyViolation("decision-log.md is missing; run --init-vault first")
            new = old if old.endswith("\n") else old + "\n"
            new += addition
            if not new.startswith(old):
                raise AppendOnlyViolation("append would rewrite existing log text")
            return new, None

        optimistic_update(self.path, transform, lock_dir=self.lock_dir)

    def entries(self) -> list[DecisionEntry]:
        try:
            return parse_entries(read_exact(self.path))
        except FileNotFoundError:
            return []
