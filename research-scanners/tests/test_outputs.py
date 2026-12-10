import json
from datetime import date
from pathlib import Path
from typing import Any

import yaml

from conftest import NOW
from core.models import Kind, RunResult, SourceResult, Status
from helpers import rec, scored
from outputs.kanban import SCHEMA, handoff_payload, write_handoff
from outputs.obsidian import append_bookmark, digest_filename, render_digest, write_digest


def frontmatter(md: str) -> dict[str, Any]:
    assert md.startswith("---\n")
    _, fm, _ = md.split("---\n", 2)
    data = yaml.safe_load(fm)
    assert isinstance(data, dict)
    return data


def sample_result(kind: Kind = Kind.GRANT) -> RunResult:
    closing = scored(
        rec(
            title="Mock closing [soon] grant",
            kind=kind,
            url="https://example.org/mock/c",
            deadline_raw="December 20, 2026",
            deadline_date=date(2026, 12, 20),
        ),
        3,
        Status.CLOSING_SOON,
    )
    new = scored(rec(title="Mock new call", kind=kind, url="https://example.org/mock/n"), 5)
    bad = SourceResult(
        "pub", "Mock Publisher", "https://example.org/mock/pub", False, 403, "blocked (HTTP 403)"
    )
    good = SourceResult("ok", "Mock OK", "https://example.org/mock/ok", True, 200)
    return RunResult(kind, "2026-12-10T07:00:00Z", [closing, new], [bad, good], dropped_expired=2)


def test_digest_filenames_use_doha_date() -> None:
    assert digest_filename(Kind.GRANT, NOW) == "2026-12-10-grants.md"
    assert (
        digest_filename(Kind.GRANT, NOW, "Family Therapy!") == "2026-12-10-grants-family-therapy.md"
    )
    assert digest_filename(Kind.CFP, NOW) == "2026-12-cfps.md"


def test_render_digest_frontmatter_sections_and_footer() -> None:
    md = render_digest(sample_result(), NOW, "keyword-fallback (Ollama offline)")
    fm = frontmatter(md)
    assert fm["type"] == "grant-digest" and fm["timezone"] == "Asia/Qatar"
    assert fm["date"] == "2026-12-10" and fm["closing_soon"] == 1 and fm["new"] == 1
    assert fm["dropped_expired"] == 2 and fm["sources_needing_check"] == ["pub"]
    assert "research" in fm["tags"]
    assert md.index("## Closing soon") < md.index("## New") < md.index("## Sources Needing Check")
    assert "| Mock Publisher | blocked (HTTP 403) |" in md
    assert "Mock closing \\[soon\\] grant" in md  # markdown escaped
    assert "(https://example.org/mock/c)" in md and "10 days left" in md
    assert "Verify on source page" in md


def test_cfp_digest_and_clean_footer(tmp_path: Path) -> None:
    res = sample_result(Kind.CFP)
    res.sources = [s for s in res.sources if s.ok]
    p = write_digest(res, tmp_path / "CFPs", NOW, "ollama:m")
    assert p.name == "2026-12-cfps.md"
    md = p.read_text(encoding="utf-8")
    assert frontmatter(md)["type"] == "cfp-digest"
    assert "All sources responded normally." in md
    assert not list((tmp_path / "CFPs").glob(".rs-*"))  # atomic write leaves no temp files


def test_empty_digest_says_so() -> None:
    md = render_digest(RunResult(Kind.GRANT, "2026-12-10T07:00:00Z"), NOW, "k")
    assert "_No new or closing-soon items this run._" in md


def test_kanban_handoff_json_and_markdown(tmp_path: Path) -> None:
    sr = scored(
        rec(
            url="https://example.org/mock/k",
            deadline_raw="March 15, 2027",
            deadline_date=date(2027, 3, 15),
        ),
        4,
    )
    j, m = write_handoff(sr, "High", tmp_path, NOW)
    data = json.loads(j.read_text())
    assert data["schema"] == SCHEMA and data["priority"] == "High" and data["column"] == "Backlog"
    assert data["source"]["url"] == "https://example.org/mock/k"
    assert data["deadline"] == {"raw": "March 15, 2027", "date": "2027-03-15"}
    assert j.name == f"rs-{sr.item_id}.json" and m.name == f"rs-{sr.item_id}.md"
    assert frontmatter(m.read_text())["priority"] == "High"
    write_handoff(sr, "Moderate", tmp_path, NOW)  # idempotent overwrite
    assert len(list(tmp_path.iterdir())) == 2
    assert json.loads(j.read_text())["priority"] == "Moderate"
    try:
        handoff_payload(sr, "Urgent", NOW)
    except ValueError:
        pass
    else:
        raise AssertionError("bad priority accepted")


def test_bookmark_is_idempotent(tmp_path: Path) -> None:
    f = tmp_path / "Bookmarks.md"
    sr = scored(rec())
    append_bookmark(f, sr, NOW)
    append_bookmark(f, sr, NOW)
    text = f.read_text()
    assert text.count(sr.item_id) == 1 and frontmatter(text)["type"] == "research-bookmarks"
