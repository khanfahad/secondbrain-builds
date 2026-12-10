"""Deterministic deadline extraction and Doha-time helpers.

Deadlines are only ever read from source text. If no explicit, fully specified
date sits next to a deadline word, the record says "Verify on source page".
Month-only phrases ("May 2027") are deliberately NOT treated as deadlines.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

from .models import VERIFY

DOHA = ZoneInfo("Asia/Qatar")

_MONTHS = (
    r"(?:Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|June?|July?|Aug(?:ust)?|"
    r"Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
)
_DATE = (
    rf"(?:{_MONTHS}\.?\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s+\d{{4}}"  # January 31, 2027
    rf"|\d{{1,2}}(?:st|nd|rd|th)?\s+{_MONTHS}\.?,?\s+\d{{4}}"  # 31 January 2027
    r"|\d{4}-\d{2}-\d{2})"  # 2027-01-31
)
DATE_RE = re.compile(_DATE, re.IGNORECASE)
_KEYWORD = (
    r"(?:deadline|due(?:\s+date)?|closes|closing\s+date|close\s+date|submission|submit\s+by|"
    r"apply\s+by|applications?\s+(?:are\s+)?due|letters?\s+of\s+intent|manuscripts?\s+due|"
    r"abstracts?\s+due)"
)
# keyword ... date   (within 80 chars, no sentence break)
_KW_THEN_DATE = re.compile(rf"{_KEYWORD}[^.\n]{{0,80}}?({_DATE})", re.IGNORECASE)
# date ... keyword   (APA style: "January 31, 2027: deadline for letters of intent")
_DATE_THEN_KW = re.compile(rf"({_DATE})[^.\n]{{0,60}}?{_KEYWORD}", re.IGNORECASE)

ROLLING_RE = re.compile(
    r"(no submission deadline|apply anytime|rolling basis|rolling deadline|"
    r"open on a rolling|accepted year[- ]round|no deadline|open until filled)",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class Deadline:
    raw: str
    when: date | None
    rolling: bool = False


def now_utc() -> datetime:
    return datetime.now(UTC)


def utc_iso(dt: datetime) -> str:
    return dt.astimezone(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def doha_today(now: datetime | None = None) -> date:
    return (now or now_utc()).astimezone(DOHA).date()


def _norm(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def parse_date_string(raw: str) -> date | None:
    """Parse one explicit date string (no fuzzy guessing). Returns None if unparseable."""
    s = _norm(raw).replace(",", "")
    s = re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", s, flags=re.IGNORECASE)
    s = s.replace(".", "")
    fmts = (
        "%Y-%m-%d",
        "%m/%d/%Y",
        "%m%d%Y",
        "%B %d %Y",
        "%b %d %Y",
        "%d %B %Y",
        "%d %b %Y",
    )
    for fmt in fmts:
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    if s[:4].lower() == "sept":  # "Sept 30 2027"
        return parse_date_string("Sep" + s[4:])
    return None


def extract_deadline(text: str, today: date) -> Deadline:
    """Find an explicit deadline in fetched text.

    Picks the earliest deadline on or after `today`; if all found deadlines are past,
    returns the latest one (so the caller can drop it as expired). `raw` is the
    verbatim (whitespace-normalised) source snippet.
    """
    if not text:
        return Deadline(VERIFY, None)
    found: list[tuple[date, str]] = []
    for rx in (_KW_THEN_DATE, _DATE_THEN_KW):
        for m in rx.finditer(text):
            d = parse_date_string(m.group(1))
            if d is not None:
                found.append((d, _norm(m.group(0))))
    if found:
        future = sorted((f for f in found if f[0] >= today), key=lambda f: f[0])
        chosen = future[0] if future else max(found, key=lambda f: f[0])
        return Deadline(chosen[1], chosen[0])
    roll = ROLLING_RE.search(text)
    if roll:
        return Deadline(_norm(roll.group(0)), None, rolling=True)
    return Deadline(VERIFY, None)


def deadline_from_field(raw: str | None, today: date) -> Deadline:
    """For structured fields (API value or a dedicated deadline element)."""
    if raw is None or not _norm(raw):
        return Deadline(VERIFY, None)
    d = parse_date_string(raw)
    if d is not None:
        return Deadline(_norm(raw), d)
    return (
        extract_deadline(raw, today)
        if DATE_RE.search(raw) or ROLLING_RE.search(raw)
        else (Deadline(VERIFY, None))
    )


def is_expired(when: date | None, today: date) -> bool:
    return when is not None and when < today


def days_left(when: date | None, today: date) -> int | None:
    return None if when is None else (when - today).days
