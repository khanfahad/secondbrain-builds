"""Data models.

`VerifiedRecord` holds only scraper-verified facts and is frozen: nothing after the
scraper (in particular the LLM layer) can change its title, URL, deadline or
timestamps. The LLM may only produce an `Assessment` (fit score + summary), which
is stored next to the record, never merged into it.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import date
from enum import StrEnum

VERIFY = "Verify on source page"


class Kind(StrEnum):
    GRANT = "grant"
    CFP = "cfp"


class Status(StrEnum):
    NEW = "New"
    CLOSING_SOON = "Closing Soon"
    SEEN = "Seen"


@dataclass(frozen=True, slots=True)
class VerifiedRecord:
    """Facts copied verbatim from a fetched source page or API response."""

    kind: Kind
    title: str
    source_id: str
    source_name: str
    verified_url: str
    deadline_raw: str
    scraped_at_utc: str
    deadline_date: date | None = None
    eligibility_raw: str = VERIFY
    page_text: str = field(default="", repr=False, compare=False)

    @property
    def item_id(self) -> str:
        """Stable short id (used for dedup and in Telegram callback data)."""
        key = f"{self.kind}|{self.source_id}|{self.verified_url}|{self.title.strip().lower()}"
        return hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


@dataclass(frozen=True, slots=True)
class Assessment:
    """The only output the LLM (or the keyword fallback) is allowed to produce."""

    fit_score: int
    summary: str
    method: str  # "ollama:<model>" or "keyword-fallback"


@dataclass(frozen=True, slots=True)
class ScoredRecord:
    record: VerifiedRecord
    assessment: Assessment
    status: Status

    @property
    def item_id(self) -> str:
        return self.record.item_id


@dataclass(slots=True)
class SourceResult:
    """What one source produced in one run (for health tracking)."""

    source_id: str
    source_name: str
    url: str
    ok: bool
    http_status: int | None = None
    error: str = ""
    records: list[VerifiedRecord] = field(default_factory=list)


@dataclass(slots=True)
class RunResult:
    kind: Kind
    run_at_utc: str
    items: list[ScoredRecord] = field(default_factory=list)
    sources: list[SourceResult] = field(default_factory=list)
    dropped_expired: int = 0
    dropped_excluded: int = 0
    dropped_seen: int = 0

    @property
    def unhealthy_sources(self) -> list[SourceResult]:
        return [s for s in self.sources if not s.ok]
