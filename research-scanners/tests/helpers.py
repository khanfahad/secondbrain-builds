"""Small builders shared by the test modules (all values are invented)."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from core.config import Profile, load_profile
from core.models import VERIFY, Assessment, Kind, ScoredRecord, Status, VerifiedRecord

ROOT = Path(__file__).resolve().parent.parent


def profile() -> Profile:
    return load_profile(ROOT / "config")


def rec(
    title: str = "Mock: Islamic psychology and family therapy call",
    url: str = "https://example.org/mock/item",
    deadline_raw: str = VERIFY,
    deadline_date: date | None = None,
    kind: Kind = Kind.GRANT,
    source_id: str = "mock_source",
    text: str = "",
    eligibility: str = VERIFY,
) -> VerifiedRecord:
    return VerifiedRecord(
        kind=kind,
        title=title,
        source_id=source_id,
        source_name="Mock Source",
        verified_url=url,
        deadline_raw=deadline_raw,
        scraped_at_utc="2026-12-10T07:00:00Z",
        deadline_date=deadline_date,
        eligibility_raw=eligibility,
        page_text=text or title,
    )


def scored(r: VerifiedRecord, score: int = 4, status: Status = Status.NEW) -> ScoredRecord:
    return ScoredRecord(r, Assessment(score, "Fits the profile. Mock summary.", "test"), status)
