"""Kanban handoff items (JSON + Markdown) for the kanban-agents inbox.

No `kanban-agents/` schema existed in the repo when this was built, so this module
defines one (documented in docs/KANBAN-HANDOFF.md). Each Telegram "Add to Kanban"
press writes `rs-<item_id>.json` and `rs-<item_id>.md` into the inbox folder; a
second press overwrites the same pair (idempotent, priority updated).
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from core.dates import utc_iso
from core.models import ScoredRecord

from .obsidian import atomic_write, md_escape_text, md_url

SCHEMA = "kanban-agents/handoff"
SCHEMA_VERSION = "1.0"
PRIORITIES = ("High", "Moderate")


def handoff_payload(sr: ScoredRecord, priority: str, now: datetime) -> dict[str, Any]:
    if priority not in PRIORITIES:
        raise ValueError(f"priority must be one of {PRIORITIES}")
    r = sr.record
    a = sr.assessment
    return {
        "schema": SCHEMA,
        "schema_version": SCHEMA_VERSION,
        "id": f"rs-{sr.item_id}",
        "created_at_utc": utc_iso(now),
        "created_by": "research-scanners",
        "column": "Backlog",
        "priority": priority,
        "type": r.kind.value,
        "title": r.title,
        "source": {
            "name": r.source_name,
            "url": r.verified_url,
            "scraped_at_utc": r.scraped_at_utc,
        },
        "deadline": {
            "raw": r.deadline_raw,
            "date": r.deadline_date.isoformat() if r.deadline_date else None,
        },
        "eligibility": r.eligibility_raw,
        "fit": {"score": a.fit_score, "summary": a.summary, "method": a.method},
        "tags": ["research", r.kind.value, priority.lower()],
        "next_action": "Open the source page and confirm the deadline and eligibility.",
    }


def write_handoff(
    sr: ScoredRecord, priority: str, inbox_dir: Path, now: datetime
) -> tuple[Path, Path]:
    payload = handoff_payload(sr, priority, now)
    base = inbox_dir / payload["id"]
    json_path = atomic_write(
        base.with_suffix(".json"), json.dumps(payload, indent=2, ensure_ascii=False) + "\n"
    )
    front = {
        k: payload[k]
        for k in ("id", "schema", "schema_version", "column", "priority", "type", "created_at_utc")
    }
    front["deadline"] = payload["deadline"]["date"] or payload["deadline"]["raw"]
    front["source_url"] = payload["source"]["url"]
    front["tags"] = payload["tags"]
    r = sr.record
    md = "\n".join(
        [
            "---",
            yaml.safe_dump(front, sort_keys=False, allow_unicode=True).rstrip(),
            "---",
            "",
            f"# {md_escape_text(r.title)}",
            "",
            f"- **Source:** [{md_escape_text(r.source_name)}]({md_url(r.verified_url)})",
            f"- **Deadline:** {md_escape_text(r.deadline_raw)}",
            f"- **Eligibility:** {md_escape_text(r.eligibility_raw)}",
            f"- **Fit:** {sr.assessment.fit_score}/5: {md_escape_text(sr.assessment.summary)}",
            "",
            "## Next steps",
            "- [ ] Confirm deadline and eligibility on the source page",
            "- [ ] Decide go / no-go",
            "",
        ]
    )
    md_path = atomic_write(base.with_suffix(".md"), md)
    return json_path, md_path
