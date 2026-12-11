"""On-demand HBKU faculty grant finder.

Each configured source is fetched politely; every record's title, URL and deadline
come from the fetched page/API. Run via `research-scanner grants [--topic ...]`,
Telegram `/grants [topic]`, or the optional weekly LaunchAgent.
"""

from __future__ import annotations

import re
from datetime import datetime
from typing import Any

import feedparser
from bs4 import Tag

from core.config import Profile, Settings, load_grant_sources
from core.dates import deadline_from_field, doha_today, utc_iso
from core.http import FetchResult, PoliteFetcher
from core.models import VERIFY, Kind, RunResult, SourceResult, VerifiedRecord
from core.scoring import RelevanceScorer
from core.state import StateDB

from .common import (
    MalformedPage,
    RecordFactory,
    abs_url,
    finalize,
    main_text,
    norm,
    parse_html,
    visible_text,
)

GRANTS_GOV_ID_RE = re.compile(r"^\d{1,12}$")
MAX_LIST_ITEMS = 60


def _fail(src: dict[str, Any], res: FetchResult | None, error: str) -> SourceResult:
    return SourceResult(
        source_id=src["id"],
        source_name=src["name"],
        url=src["url"],
        ok=False,
        http_status=res.status if res else None,
        error=error,
    )


def _ok(src: dict[str, Any], res: FetchResult, records: list[VerifiedRecord]) -> SourceResult:
    return SourceResult(
        source_id=src["id"],
        source_name=src["name"],
        url=src["url"],
        ok=True,
        http_status=res.status,
        records=records,
    )


def scan_grants_gov(
    src: dict[str, Any], fetcher: PoliteFetcher, factory: RecordFactory, topic: str | None
) -> SourceResult:
    keywords = [topic] if topic else list(src.get("keywords", ["psychology"]))
    detail_tpl = str(
        src.get("public_detail_url", "https://www.grants.gov/search-results-detail/{id}")
    )
    records: list[VerifiedRecord] = []
    last: FetchResult | None = None
    for kw in keywords:
        body = {
            "keyword": kw,
            "oppStatuses": src.get("opp_statuses", "posted|forecasted"),
            "eligibilities": src.get("eligibilities", "99|25"),
            "rows": int(src.get("rows", 25)),
        }
        res = fetcher.post_json(src["url"], body)
        last = res
        if not res.ok:
            return _fail(src, res, res.error or "request failed")
        try:
            payload = res.json()
            hits = payload["data"]["oppHits"]
            if not isinstance(hits, list):
                raise TypeError("oppHits is not a list")
        except (ValueError, KeyError, TypeError) as exc:
            return _fail(src, res, f"unexpected API response ({type(exc).__name__})")
        for hit in hits:
            if not isinstance(hit, dict):
                continue
            opp_id = str(hit.get("id", "")).strip()
            title = norm(str(hit.get("title", "")))
            if not GRANTS_GOV_ID_RE.match(opp_id) or not title:
                continue
            agency = norm(str(hit.get("agencyName") or hit.get("agency") or ""))
            text = (
                f"{title}. Agency: {agency}. Opportunity number: {hit.get('number', '')}. "
                f"Status: {hit.get('oppStatus', '')}. Keyword: {kw}."
            )
            close = str(hit.get("closeDate") or "").strip()
            records.append(
                factory.make(
                    title=title,
                    url=detail_tpl.format(id=opp_id),
                    text=text,
                    deadline=deadline_from_field(close, factory.today),
                    eligibility=VERIFY,
                )
            )
    assert last is not None
    return _ok(src, last, records)


def scan_rss(src: dict[str, Any], res: FetchResult, factory: RecordFactory) -> SourceResult:
    feed = feedparser.parse(res.text)
    if feed.get("bozo") and not feed.get("entries"):
        return _fail(src, res, "malformed RSS/Atom feed")
    records = []
    for e in feed.get("entries", [])[:MAX_LIST_ITEMS]:
        link = abs_url(src["url"], e.get("link"))
        title = norm(e.get("title", ""))
        if not link or not title:
            continue
        text = norm(f"{title}. {e.get('summary', '')}")
        records.append(factory.make(title, link, text))
    return _ok(src, res, records)


def scan_html(src: dict[str, Any], res: FetchResult, factory: RecordFactory) -> SourceResult:
    try:
        soup = parse_html(res.text)
    except MalformedPage as exc:
        return _fail(src, res, str(exc))
    base = res.final_url or src["url"]
    kind = src["type"]
    records: list[VerifiedRecord] = []

    if kind == "html_page":
        text = main_text(soup)
        h1 = soup.find("h1")
        title = src.get("title") or (norm(h1.get_text(" ")) if h1 else src["name"])
        records.append(factory.make(str(title), src["url"], text))
        return _ok(src, res, records)

    if kind == "html_list":
        items = soup.select(str(src.get("item_selector", "a")))
        if not items:
            return _fail(src, res, "no items matched item_selector (page structure changed?)")
        seen: set[str] = set()
        for it in items[: MAX_LIST_ITEMS * 3]:
            link_el: Tag | None
            title_el: Tag | None
            if it.name == "a":
                link_el = title_el = it
            else:
                link_el = it.select_one(str(src.get("link_selector", "a")))
                title_el = it.select_one(str(src.get("title_selector", "a"))) or link_el
            if link_el is None or title_el is None:
                continue
            url = abs_url(base, str(link_el.get("href", "")))
            title = norm(title_el.get_text(" "))
            if not url or url in seen or len(title) < 6:
                continue
            seen.add(url)
            text = visible_text(it if it.name != "a" else (it.parent or it))
            dl = None
            dsel = src.get("deadline_selector")
            if dsel and it.name != "a":
                d_el = it.select_one(str(dsel))
                if d_el is not None:
                    dl = deadline_from_field(norm(d_el.get_text(" ")), factory.today)
            records.append(factory.make(title, url, f"{title}. {text}", deadline=dl))
            if len(records) >= MAX_LIST_ITEMS:
                break
        return _ok(src, res, records)

    if kind == "html_table":
        rows = soup.select(str(src.get("row_selector", "table tr")))
        t_col = int(src.get("title_col", 0))
        d_col = int(src.get("deadline_col", 1))
        data_rows = 0
        for row in rows:
            cells = row.find_all("td")
            if len(cells) <= max(t_col, d_col):
                continue
            data_rows += 1
            title_cell = cells[t_col]
            title = norm(title_cell.get_text(" "))
            a = title_cell.find("a", href=True)
            url = abs_url(base, str(a.get("href"))) if a is not None else src["url"]
            if not title or not url:
                continue
            dl = deadline_from_field(norm(cells[d_col].get_text(" ")), factory.today)
            records.append(factory.make(title, url, visible_text(row), deadline=dl))
        if data_rows == 0:
            return _fail(src, res, "no table rows found (page structure changed?)")
        return _ok(src, res, records)

    return _fail(src, res, f"unknown source type {kind!r}")


def scan_source(
    src: dict[str, Any], fetcher: PoliteFetcher, factory: RecordFactory, topic: str | None
) -> SourceResult:
    try:
        if src["type"] == "grants_gov_api":
            return scan_grants_gov(src, fetcher, factory, topic)
        res = fetcher.get(src["url"])
        if not res.ok:
            return _fail(src, res, res.error or f"HTTP {res.status}")
        if src["type"] == "rss":
            return scan_rss(src, res, factory)
        return scan_html(src, res, factory)
    except Exception as exc:  # one broken parser must never stop the run
        return _fail(src, None, f"parser error: {type(exc).__name__}: {exc}"[:300])


def run_grants(
    settings: Settings,
    profile: Profile,
    fetcher: PoliteFetcher,
    scorer: RelevanceScorer,
    db: StateDB,
    now: datetime,
    topic: str | None = None,
    include_seen: bool = False,
    dry_run: bool = False,
    only: list[str] | None = None,
) -> RunResult:
    defaults, sources = load_grant_sources(settings.config_dir)
    closing = int(defaults.get("closing_soon_days", settings.closing_soon_days))
    results: list[SourceResult] = []
    for src in sources:
        if not src.get("enabled", True) or (only and src["id"] not in only):
            continue
        factory = RecordFactory(Kind.GRANT, src["id"], src["name"], utc_iso(now), doha_today(now))
        results.append(scan_source(src, fetcher, factory, topic))
    return finalize(
        Kind.GRANT,
        results,
        profile,
        scorer,
        db,
        now,
        closing,
        topic=topic,
        include_seen=include_seen,
        dry_run=dry_run,
    )
