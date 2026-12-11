"""Monthly top-20 psychology journal Call-for-Papers / Special-Issue scanner.

Per-publisher adapters turn a fetched CFP listing into records. A blocked request
(403/429), robots.txt refusal, 404, malformed HTML or a page whose structure no
longer matches is recorded in SQLite source health and reported in the digest's
"Sources Needing Check" footer; it never aborts the run.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import datetime
from typing import Any

import feedparser
from bs4 import BeautifulSoup, Tag

from core.config import Profile, Settings, load_journals
from core.dates import DATE_RE, doha_today, utc_iso
from core.http import FetchResult, PoliteFetcher
from core.models import Kind, RunResult, SourceResult, VerifiedRecord
from core.scoring import RelevanceScorer
from core.state import StateDB

from .common import (
    CLOSED_RE,
    MalformedPage,
    RecordFactory,
    abs_url,
    finalize,
    link_items,
    norm,
    parse_html,
    visible_text,
)

CFP_TEXT = (
    r"(call for (papers|submissions|proposals|abstracts)|special (issue|section|collection)|cfp\b)"
)
HEADING_TAGS = ("h1", "h2", "h3", "h4", "h5")
TM_RE = re.compile(r"[®™]")


class StructureChanged(ValueError):
    """The page parsed, but none of the adapter's landmarks were found."""


Adapter = Callable[
    [BeautifulSoup, str, dict[str, Any], RecordFactory], tuple[list[VerifiedRecord], int]
]


def _key(s: str) -> str:
    return norm(TM_RE.sub("", s)).lower().rstrip(":")


def adapt_apa(
    soup: BeautifulSoup, base: str, journal: dict[str, Any], f: RecordFactory
) -> tuple[list[VerifiedRecord], int]:
    """APA's shared calls-for-papers page: journal names as headings (or bold lines),
    each followed by a list of calls (link + deadline lines)."""
    want = _key(str(journal["match"]))
    current: str | None = None
    headings_with_items = 0
    last_heading_counted: str | None = None
    records: list[VerifiedRecord] = []
    closed = 0
    for el in soup.find_all([*HEADING_TAGS, "strong", "b", "li"]):
        if el.name != "li":
            if el.find_parent("li") is not None:
                continue
            text = norm(el.get_text(" "))
            if el.name in ("strong", "b"):
                # only a standalone bold line counts (not "**Jan 31, 2027**: deadline")
                parent = el.parent
                if not isinstance(parent, Tag) or norm(parent.get_text(" ")) != text:
                    continue
            if 3 <= len(text) <= 120 and not DATE_RE.search(text):
                current = _key(text)
            continue
        if current is None:
            continue
        if current != last_heading_counted:
            headings_with_items += 1
            last_heading_counted = current
        if not (current == want or current.startswith(want)):
            continue
        text = visible_text(el)
        if CLOSED_RE.search(text):
            closed += 1
            continue
        a = el.find("a", href=True)
        url = abs_url(base, str(a.get("href"))) if isinstance(a, Tag) else None
        title = norm(a.get_text(" ")) if isinstance(a, Tag) else norm(text.split(":")[0])
        records.append(f.make(title or text[:120], url or base, f"{journal['name']}: {text}"))
    if headings_with_items == 0:
        raise StructureChanged("no journal headings with call lists found on APA page")
    return records, closed


def adapt_tandf(
    soup: BeautifulSoup, base: str, journal: dict[str, Any], f: RecordFactory
) -> tuple[list[VerifiedRecord], int]:
    return link_items(soup, base, f, ("special_issues", "special-issue", "callforpapers"), CFP_TEXT)


def adapt_springer(
    soup: BeautifulSoup, base: str, journal: dict[str, Any], f: RecordFactory
) -> tuple[list[VerifiedRecord], int]:
    return link_items(soup, base, f, ("/collections/",), CFP_TEXT)


def adapt_wiley(
    soup: BeautifulSoup, base: str, journal: dict[str, Any], f: RecordFactory
) -> tuple[list[VerifiedRecord], int]:
    return link_items(soup, base, f, ("call-for-papers", "callforpapers", "/toc/"), CFP_TEXT)


def adapt_sage(
    soup: BeautifulSoup, base: str, journal: dict[str, Any], f: RecordFactory
) -> tuple[list[VerifiedRecord], int]:
    return link_items(
        soup, base, f, ("call-for-papers", "callforpapers", "call_for_papers"), CFP_TEXT
    )


def adapt_elsevier(
    soup: BeautifulSoup, base: str, journal: dict[str, Any], f: RecordFactory
) -> tuple[list[VerifiedRecord], int]:
    return link_items(soup, base, f, ("/special-issue/", "call-for-papers"), CFP_TEXT)


def adapt_generic(
    soup: BeautifulSoup, base: str, journal: dict[str, Any], f: RecordFactory
) -> tuple[list[VerifiedRecord], int]:
    return link_items(
        soup, base, f, ("call-for-papers", "special-issue", "special_issue"), CFP_TEXT
    )


ADAPTERS: dict[str, Adapter] = {
    "apa": adapt_apa,
    "tandf": adapt_tandf,
    "springer": adapt_springer,
    "wiley": adapt_wiley,
    "sage": adapt_sage,
    "elsevier": adapt_elsevier,
    "generic": adapt_generic,
}


def _rss_records(
    res: FetchResult, journal: dict[str, Any], f: RecordFactory
) -> list[VerifiedRecord]:
    feed = feedparser.parse(res.text)
    if feed.get("bozo") and not feed.get("entries"):
        raise MalformedPage("malformed RSS/Atom feed")
    out = []
    rx = re.compile(CFP_TEXT, re.I)
    for e in feed.get("entries", []):
        title = norm(e.get("title", ""))
        link = abs_url(journal["url"], e.get("link"))
        summary = norm(e.get("summary", ""))
        if not title or not link or not rx.search(f"{title} {summary}"):
            continue
        out.append(f.make(title, link, f"{journal['name']}: {title}. {summary}"))
    return out


def scan_journal(
    journal: dict[str, Any], res: FetchResult, factory: RecordFactory
) -> tuple[SourceResult, int]:
    base = SourceResult(
        source_id=journal["id"],
        source_name=journal["name"],
        url=journal["url"],
        ok=False,
        http_status=res.status,
    )
    if not res.ok:
        base.error = res.error or f"HTTP {res.status}"
        return base, 0
    try:
        if journal["adapter"] == "rss":
            records, closed = _rss_records(res, journal, factory), 0
        else:
            adapter = ADAPTERS.get(str(journal["adapter"]))
            if adapter is None:
                base.error = f"unknown adapter {journal['adapter']!r}"
                return base, 0
            soup = parse_html(res.text)
            records, closed = adapter(soup, res.final_url or journal["url"], journal, factory)
    except (MalformedPage, StructureChanged) as exc:
        base.error = str(exc)
        return base, 0
    except Exception as exc:  # parser bug on odd HTML must not stop the run
        base.error = f"parser error: {type(exc).__name__}: {exc}"[:300]
        return base, 0
    base.ok = True
    base.records = records
    return base, closed


def run_cfps(
    settings: Settings,
    profile: Profile,
    fetcher: PoliteFetcher,
    scorer: RelevanceScorer,
    db: StateDB,
    now: datetime,
    include_seen: bool = False,
    dry_run: bool = False,
    only: list[str] | None = None,
) -> RunResult:
    journals = load_journals(settings.config_dir)
    cache: dict[str, FetchResult] = {}  # APA's 7 journals share one page: fetch it once
    results: list[SourceResult] = []
    closed_total = 0
    for j in journals:
        if not j.get("enabled", True) or (only and j["id"] not in only):
            continue
        url = str(j["url"])
        if url not in cache:
            cache[url] = fetcher.get(url)
        factory = RecordFactory(
            Kind.CFP, j["id"], f"{j['name']} ({j['publisher']})", utc_iso(now), doha_today(now)
        )
        sr, closed = scan_journal(j, cache[url], factory)
        closed_total += closed
        results.append(sr)
    return finalize(
        Kind.CFP,
        results,
        profile,
        scorer,
        db,
        now,
        settings.closing_soon_days,
        include_seen=include_seen,
        dry_run=dry_run,
        pre_dropped_expired=closed_total,
    )
