"""Shared scanner plumbing: HTML helpers, record building, and the run pipeline
(expiry filter -> exclusions -> topic -> dedup/status -> scoring -> state)."""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup, Tag

from core.config import Profile
from core.dates import Deadline, days_left, doha_today, extract_deadline, is_expired, utc_iso
from core.models import (
    VERIFY,
    Kind,
    RunResult,
    ScoredRecord,
    SourceResult,
    Status,
    VerifiedRecord,
)
from core.scoring import RelevanceScorer, is_excluded, matches_topic
from core.state import StateDB

CLOSED_RE = re.compile(
    r"(closed for submissions|submissions? (?:are |is )?closed|call (?:is )?closed|"
    r"no longer accepting)",
    re.I,
)
ELIG_RE = re.compile(r"[^.\n]*\beligib\w*[^.\n]*[.]?", re.I)
WS_RE = re.compile(r"\s+")
MAX_PAGE_TEXT = 20000


class MalformedPage(ValueError):
    """The fetched document is not usable HTML/XML (empty, truncated, binary...)."""


def norm(text: str) -> str:
    return WS_RE.sub(" ", text or "").strip()


def parse_html(text: str) -> BeautifulSoup:
    if not text or len(text.strip()) < 40 or "<" not in text:
        raise MalformedPage("empty or non-HTML response")
    soup = BeautifulSoup(text, "html.parser")
    if soup.find(["body", "html", "div", "table", "ul", "article", "main"]) is None:
        raise MalformedPage("no HTML structure found (malformed page)")
    for bad in soup(["script", "style", "noscript", "template", "svg"]):
        bad.decompose()
    return soup


def visible_text(node: Tag | BeautifulSoup) -> str:
    return norm(node.get_text(" "))[:MAX_PAGE_TEXT]


def main_text(soup: BeautifulSoup) -> str:
    for sel in ("main", "article", "[role=main]", "#content", ".content", "body"):
        node = soup.select_one(sel)
        if node is not None and len(visible_text(node)) > 80:
            return visible_text(node)
    return visible_text(soup)


def abs_url(base: str, href: str | None) -> str | None:
    if not href:
        return None
    href = href.strip()
    if href.startswith(("mailto:", "javascript:", "tel:", "#")):
        return None
    full = urljoin(base, href)
    parts = urlsplit(full)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return None
    return full.split("#", 1)[0]


def eligibility_from_text(text: str) -> str:
    """First sentence of the source that talks about eligibility, verbatim; else VERIFY."""
    m = ELIG_RE.search(text or "")
    if not m:
        return VERIFY
    s = norm(m.group(0))
    return s[:240] if len(s) >= 15 else VERIFY


def container_of(a: Tag, max_chars: int = 1500) -> Tag:
    """Smallest reasonable block around a link (li/article/tr/section/div)."""
    node: Tag = a
    best: Tag = a
    for _ in range(5):
        parent = node.parent
        if not isinstance(parent, Tag) or parent.name in ("body", "html", "[document]"):
            break
        if len(visible_text(parent)) > max_chars:
            break
        node = parent
        if parent.name in ("li", "article", "tr", "section", "div", "dd", "p"):
            best = parent
            if parent.name in ("li", "article", "tr"):
                break
    return best


@dataclass(slots=True)
class RecordFactory:
    kind: Kind
    source_id: str
    source_name: str
    scraped_at_utc: str
    today: date

    def make(
        self,
        title: str,
        url: str,
        text: str,
        deadline: Deadline | None = None,
        eligibility: str | None = None,
    ) -> VerifiedRecord:
        dl = deadline if deadline is not None else extract_deadline(text, self.today)
        return VerifiedRecord(
            kind=self.kind,
            title=norm(title)[:300],
            source_id=self.source_id,
            source_name=self.source_name,
            verified_url=url,
            deadline_raw=dl.raw,
            deadline_date=dl.when,
            scraped_at_utc=self.scraped_at_utc,
            eligibility_raw=eligibility if eligibility else eligibility_from_text(text),
            page_text=norm(text)[:MAX_PAGE_TEXT],
        )


def link_items(
    soup: BeautifulSoup,
    base_url: str,
    factory: RecordFactory,
    href_patterns: Sequence[str] = (),
    text_pattern: str | None = None,
    skip_closed: bool = True,
) -> tuple[list[VerifiedRecord], int]:
    """Records for every anchor whose href or text matches. Returns (records, closed_count)."""
    text_rx = re.compile(text_pattern, re.I) if text_pattern else None
    out: list[VerifiedRecord] = []
    seen_urls: set[str] = set()
    closed = 0
    for a in soup.find_all("a", href=True):
        href = str(a.get("href", ""))
        label = norm(a.get_text(" "))
        hit_href = any(p.lower() in href.lower() for p in href_patterns)
        hit_text = bool(text_rx and text_rx.search(label))
        if not (hit_href or hit_text):
            continue
        url = abs_url(base_url, href)
        if url is None or url in seen_urls or len(label) < 6:
            continue
        box = container_of(a)
        text = visible_text(box)
        if skip_closed and CLOSED_RE.search(text):
            closed += 1
            continue
        heading = box.find(["h2", "h3", "h4", "h5"]) if isinstance(box, Tag) else None
        title = norm(heading.get_text(" ")) if heading is not None else label
        if title.lower() in ("call for papers", "read more", "learn more", "view"):
            title = label if label.lower() != title.lower() else f"{factory.source_name}: {title}"
        seen_urls.add(url)
        out.append(factory.make(title, url, text))
    return out, closed


# ------------------------------------------------------------------ pipeline
def finalize(
    kind: Kind,
    sources: list[SourceResult],
    profile: Profile,
    scorer: RelevanceScorer,
    db: StateDB,
    now: datetime,
    closing_soon_days: int,
    topic: str | None = None,
    include_seen: bool = False,
    dry_run: bool = False,
    pre_dropped_expired: int = 0,
) -> RunResult:
    today = doha_today(now)
    now_iso = utc_iso(now)
    result = RunResult(kind=kind, run_at_utc=now_iso, sources=sources)
    result.dropped_expired = pre_dropped_expired
    candidates: list[tuple[VerifiedRecord, Status]] = []
    seen_ids: set[str] = set()
    for rec in _all_records(sources):
        if rec.item_id in seen_ids:
            continue
        seen_ids.add(rec.item_id)
        if is_expired(rec.deadline_date, today):
            result.dropped_expired += 1
            continue
        if is_excluded(rec, profile):
            result.dropped_excluded += 1
            continue
        if not matches_topic(rec, topic):
            continue
        dleft = days_left(rec.deadline_date, today)
        closing = dleft is not None and 0 <= dleft <= closing_soon_days
        info = db.seen(rec.item_id)
        if info is None:
            status = Status.CLOSING_SOON if closing else Status.NEW
        elif info.user_action == "dismiss" and not include_seen:
            result.dropped_seen += 1
            continue
        elif closing and not info.closing_alerted:
            status = Status.CLOSING_SOON
        elif include_seen:
            status = Status.SEEN
        else:
            result.dropped_seen += 1
            if not dry_run:
                db.touch_seen(rec.item_id, now_iso)
            continue
        candidates.append((rec, status))

    for rec, status in candidates:
        assessment = scorer.assess(rec, topic)
        sr = ScoredRecord(rec, assessment, status)
        result.items.append(sr)
        if not dry_run:
            db.upsert_item(sr, now_iso)
    if not dry_run:
        for s in sources:
            db.record_source(kind, s, now_iso)

    order = {Status.CLOSING_SOON: 0, Status.NEW: 1, Status.SEEN: 2}
    result.items.sort(
        key=lambda s: (
            order[s.status],
            -s.assessment.fit_score,
            s.record.deadline_date or date.max,
            s.record.title.lower(),
        )
    )
    return result


def _all_records(sources: Iterable[SourceResult]) -> Iterable[VerifiedRecord]:
    for s in sources:
        yield from s.records
