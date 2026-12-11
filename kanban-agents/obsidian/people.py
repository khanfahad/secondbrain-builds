"""Sender context from ``People/*.md`` notes (frontmatter only, read-only)."""

from __future__ import annotations

from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field

from kanban_core.models import Tier


class PersonContext(BaseModel):
    model_config = ConfigDict(extra="ignore")

    note: str = ""
    name: str = ""
    role: str = ""
    organization: str = ""
    relationship: str = ""
    default_tier: Tier | None = None
    response_style: str = ""
    emails: list[str] = Field(default_factory=list)
    email_domains: list[str] = Field(default_factory=list)
    aliases: list[str] = Field(default_factory=list)


def _frontmatter(text: str) -> dict[str, object]:
    if not text.startswith("---"):
        return {}
    parts = text.split("---", 2)
    if len(parts) < 3:
        return {}
    data = yaml.safe_load(parts[1])
    return data if isinstance(data, dict) else {}


def load_people(people_dir: Path) -> list[PersonContext]:
    people: list[PersonContext] = []
    if not people_dir.is_dir():
        return people
    for path in sorted(people_dir.glob("*.md")):
        if path.name.startswith("_"):
            continue
        try:
            data = _frontmatter(path.read_text(encoding="utf-8"))
            people.append(PersonContext.model_validate({**data, "note": path.stem}))
        except (OSError, ValueError, yaml.YAMLError):
            continue
    return people


def lookup(people: list[PersonContext], sender: str, address: str | None) -> PersonContext | None:
    addr = (address or "").lower()
    domain = addr.rsplit("@", 1)[1] if "@" in addr else ""
    name = sender.strip().lower()
    for p in people:
        if addr and addr in (e.lower() for e in p.emails):
            return p
    for p in people:
        names = [p.name.lower(), p.note.lower(), *(a.lower() for a in p.aliases)]
        if name and name in names:
            return p
    for p in people:
        if domain and domain in (d.lower() for d in p.email_domains):
            return p
    return None
