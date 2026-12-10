"""``System/priority-rules.md``: human-readable notes plus one machine-readable block.

The machine block is a fenced code block whose info string is ``yaml kanban-rules``.
Everything outside that block is yours and is never rewritten.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import TypeVar

import yaml
from pydantic import BaseModel, ConfigDict, Field, computed_field

from kanban_core.models import ClearedItem, Mode, Source, Tier
from obsidian.atomic import optimistic_update, read_exact

T = TypeVar("T")

BLOCK_RE = re.compile(
    r"(^```yaml kanban-rules[ \t]*\r?\n)(.*?)(^```[ \t]*$)", re.DOTALL | re.MULTILINE
)
RULE_ID = r"^[a-z0-9][a-z0-9_-]{1,63}$"


class RulesFormatError(ValueError):
    pass


class RuleMatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sources: list[Source] = Field(default_factory=list)
    sender_domains: list[str] = Field(default_factory=list)
    sender_contains: list[str] = Field(default_factory=list)
    subject_keywords: list[str] = Field(default_factory=list)
    body_keywords: list[str] = Field(default_factory=list)

    def is_empty(self) -> bool:
        return not any(
            (
                self.sources,
                self.sender_domains,
                self.sender_contains,
                self.subject_keywords,
                self.body_keywords,
            )
        )

    def matches(self, item: ClearedItem) -> bool:
        if self.is_empty():
            return False
        if self.sources and item.source not in self.sources:
            return False
        dom = item.sender_domain or ""
        if self.sender_domains and not any(
            dom == d.lower() or dom.endswith("." + d.lower()) for d in self.sender_domains
        ):
            return False
        sender = f"{item.sender} {item.sender_address or ''}".lower()
        if self.sender_contains and not any(s.lower() in sender for s in self.sender_contains):
            return False
        subj = item.subject.lower()
        if self.subject_keywords and not any(k.lower() in subj for k in self.subject_keywords):
            return False
        body = item.body.lower()
        return not (self.body_keywords and not any(k.lower() in body for k in self.body_keywords))


class RuleCalibration(BaseModel):
    model_config = ConfigDict(extra="ignore")

    mode: Mode = "calibrating"
    streak: int = Field(default=0, ge=0)
    matches: int = Field(default=0, ge=0)
    agreements: int = Field(default=0, ge=0)
    overrides: int = Field(default=0, ge=0)
    graduated_at: datetime | None = None

    @computed_field  # type: ignore[prop-decorator]
    @property
    def confidence(self) -> float:
        return round(self.agreements / self.matches, 3) if self.matches else 0.0


class Rule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=RULE_ID)
    description: str = ""
    tier: Tier
    priority: int = 100
    match: RuleMatch
    calibration: RuleCalibration = Field(default_factory=RuleCalibration)


class RulesSpec(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_version: int = 1
    rules: list[Rule] = Field(default_factory=list)

    def get(self, rule_id: str) -> Rule | None:
        return next((r for r in self.rules if r.id == rule_id), None)

    def match(self, item: ClearedItem) -> Rule | None:
        for rule in sorted(self.rules, key=lambda r: (r.priority, r.id)):
            if rule.match.matches(item):
                return rule
        return None


def parse_rules(text: str) -> RulesSpec:
    m = BLOCK_RE.search(text)
    if m is None:
        raise RulesFormatError("no ```yaml kanban-rules block found in priority-rules.md")
    data = yaml.safe_load(m.group(2)) or {}
    if not isinstance(data, dict):
        raise RulesFormatError("kanban-rules block must be a YAML mapping")
    spec = RulesSpec.model_validate(data)
    ids = [r.id for r in spec.rules]
    if len(ids) != len(set(ids)):
        raise RulesFormatError("duplicate rule ids in kanban-rules block")
    return spec


def dump_spec(spec: RulesSpec) -> str:
    data = spec.model_dump(mode="json")
    return yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=100)


def render_rules(text: str, spec: RulesSpec) -> str:
    m = BLOCK_RE.search(text)
    if m is None:
        raise RulesFormatError("no ```yaml kanban-rules block found in priority-rules.md")
    return text[: m.start(2)] + dump_spec(spec) + text[m.end(2) :]


def sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


class RulesStore:
    def __init__(self, path: Path, lock_dir: Path) -> None:
        self.path = path
        self.lock_dir = lock_dir

    def read_text(self) -> str:
        return read_exact(self.path)

    def read(self) -> RulesSpec:
        return parse_rules(self.read_text())

    def update(self, mutate: Callable[[RulesSpec], T]) -> T:
        def transform(old: str) -> tuple[str, T]:
            spec = parse_rules(old)
            result = mutate(spec)
            return render_rules(old, spec), result

        return optimistic_update(self.path, transform, lock_dir=self.lock_dir)
