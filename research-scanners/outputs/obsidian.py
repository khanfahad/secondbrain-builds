"""Obsidian Markdown digests with YAML frontmatter and clickable source links."""

from __future__ import annotations

import os
import re
import tempfile
from datetime import datetime
from pathlib import Path

import yaml

from core.dates import DOHA, days_left, doha_today
from core.models import Kind, RunResult, ScoredRecord, Status


def md_escape_text(s: str) -> str:
    return re.sub(r"([\[\]*_`|<>])", r"\\\1", s)


def md_url(url: str) -> str:
    return url.replace(" ", "%20").replace("(", "%28").replace(")", "%29").replace("<", "%3C")


def slugify(s: str, max_len: int = 40) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")
    return s[:max_len].strip("-") or "topic"


def digest_filename(kind: Kind, now: datetime, topic: str | None = None) -> str:
    local = now.astimezone(DOHA)
    if kind is Kind.CFP:
        return f"{local:%Y-%m}-cfps.md"
    suffix = f"-{slugify(topic)}" if topic else ""
    return f"{local:%Y-%m-%d}-grants{suffix}.md"


def _deadline_line(sr: ScoredRecord, now: datetime) -> str:
    r = sr.record
    dl = days_left(r.deadline_date, doha_today(now))
    extra = f" ({dl} days left)" if dl is not None else ""
    return f"{md_escape_text(r.deadline_raw)}{extra}"


def render_item(sr: ScoredRecord, now: datetime) -> str:
    r = sr.record
    a = sr.assessment
    return "\n".join(
        [
            f"### [{md_escape_text(r.title)}]({md_url(r.verified_url)})",
            f"- **Status:** {sr.status.value}",
            f"- **Source:** {md_escape_text(r.source_name)}",
            f"- **Deadline:** {_deadline_line(sr, now)}",
            f"- **Eligibility:** {md_escape_text(r.eligibility_raw)}",
            f"- **Fit:** {a.fit_score}/5 ({a.method})",
            f"- **Why:** {md_escape_text(a.summary)}",
            f"- **Scraped (UTC):** {r.scraped_at_utc}",
            f"- **ID:** `{sr.item_id}`",
            "",
        ]
    )


def render_digest(
    result: RunResult, now: datetime, scorer_mode: str, topic: str | None = None
) -> str:
    local = now.astimezone(DOHA)
    is_grant = result.kind is Kind.GRANT
    bad = result.unhealthy_sources
    front = {
        "type": "grant-digest" if is_grant else "cfp-digest",
        "date": local.strftime("%Y-%m-%d") if is_grant else local.strftime("%Y-%m"),
        "generated_at_doha": local.strftime("%Y-%m-%d %H:%M"),
        "generated_at_utc": result.run_at_utc,
        "timezone": "Asia/Qatar",
        "topic": topic or "",
        "scoring": scorer_mode,
        "items": len(result.items),
        "closing_soon": sum(1 for s in result.items if s.status is Status.CLOSING_SOON),
        "new": sum(1 for s in result.items if s.status is Status.NEW),
        "dropped_expired": result.dropped_expired,
        "dropped_previously_seen": result.dropped_seen,
        "sources_checked": len(result.sources),
        "sources_needing_check": [s.source_id for s in bad],
        "tags": ["research", "grants" if is_grant else "cfp", "research-scanner"],
    }
    title = (
        f"Grant digest {local:%Y-%m-%d}" + (f": {topic}" if topic else "")
        if is_grant
        else f"Psychology journal calls for papers, {local:%B %Y}"
    )
    lines = [
        "---",
        yaml.safe_dump(front, sort_keys=False, allow_unicode=True).rstrip(),
        "---",
        "",
        f"# {md_escape_text(title)}",
        "",
        "> Titles, links and deadlines are copied from each source page. Fit scores and "
        "summaries are generated locally and are advisory. Always confirm deadline and "
        "eligibility on the source page.",
        "",
    ]
    groups = [
        (Status.CLOSING_SOON, "## Closing soon (under 30 days)"),
        (Status.NEW, "## New"),
        (Status.SEEN, "## Previously seen"),
    ]
    for status, heading in groups:
        items = [s for s in result.items if s.status is status]
        if not items:
            continue
        lines += [heading, ""]
        lines += [render_item(s, now) for s in items]
    if not result.items:
        lines += ["_No new or closing-soon items this run._", ""]

    lines += ["## Sources Needing Check", ""]
    if bad:
        lines += ["| Source | Problem | URL |", "|---|---|---|"]
        for s in bad:
            lines.append(
                f"| {md_escape_text(s.source_name)} | {md_escape_text(s.error)} | "
                f"[open]({md_url(s.url)}) |"
            )
    else:
        lines.append("All sources responded normally.")
    lines.append("")
    return "\n".join(lines)


def atomic_write(path: Path, content: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".rs-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(content)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)
    return path


def write_digest(
    result: RunResult, out_dir: Path, now: datetime, scorer_mode: str, topic: str | None = None
) -> Path:
    path = out_dir / digest_filename(result.kind, now, topic)
    return atomic_write(path, render_digest(result, now, scorer_mode, topic))


def append_bookmark(bookmarks_file: Path, sr: ScoredRecord, now: datetime) -> Path:
    r = sr.record
    local = now.astimezone(DOHA)
    if not bookmarks_file.exists():
        atomic_write(
            bookmarks_file,
            "---\ntype: research-bookmarks\ntags: [research, bookmarks]\n---\n\n"
            "# Research bookmarks\n\n",
        )
    line = (
        f"- [ ] [{md_escape_text(r.title)}]({md_url(r.verified_url)}): "
        f"{r.kind.value}, deadline {md_escape_text(r.deadline_raw)} "
        f"(bookmarked {local:%Y-%m-%d}, id `{sr.item_id}`)\n"
    )
    existing = bookmarks_file.read_text(encoding="utf-8")
    if f"`{sr.item_id}`" not in existing:
        atomic_write(bookmarks_file, existing + line)
    return bookmarks_file
