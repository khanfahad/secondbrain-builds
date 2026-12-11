"""End-to-end runs through the real CLI entry point with the real config files.

Every network call (funders, publishers, Grants.gov, Ollama, Telegram) is served by
httpx.MockTransport from the MOCK fixtures in tests/fixtures/. No live internet.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
import yaml

import cli
from conftest import (
    NOW,
    Router,
    TelegramMock,
    fixture_bytes,
    fixture_text,
    no_sleep,
    ollama_transport,
)
from core.config import load_settings
from core.models import Kind

pytestmark = pytest.mark.e2e

APA = "https://www.apa.org/pubs/journals/resources/calls-for-papers"
GG = "https://api.grants.gov/v1/api/search2"


def grant_router() -> Router:
    r = Router()
    r.add(
        "https://qrdi.org.qa/en-US/Scientific-Research/National-Research-Program",
        fixture_text("qrdi_program.html"),
    )
    # qrdi_scientific_research: no route -> 404 (page moved)
    r.add("https://hbku.edu.qa/en/node/17258", "Forbidden", 403)
    r.add(
        "https://www.qfi.org/news/call-for-research-proposals-2025/", fixture_bytes("malformed.bin")
    )
    r.add(GG, fixture_text("grants_gov_search2.json"), method="POST")
    r.add("https://www.templeton.org/grants/apply-for-grant", fixture_text("templeton_page.html"))
    r.add("https://templeton.org/grants/grant-calendar", "slow down", 429)
    r.add("https://www.apa.org/about/awards", fixture_text("apa_awards_list.html"))
    r.add(
        "https://wellcome.org/grant-funding/guidance/scheme-application-deadlines",
        fixture_text("wellcome_table.html"),
    )
    r.add(
        "https://wellcome.org/research-funding/schemes/wellcome-discovery-awards",
        fixture_text("qrdi_program.html").replace(
            "National Research Program", "Discovery Awards mock page"
        ),
    )
    return r


def cfp_router() -> Router:
    r = Router(disallow_hosts={"www.sciencedirect.com"})
    r.add(APA, fixture_text("apa_calls_for_papers.html"))
    r.add(
        "https://www.tandfonline.com/journals/cmhr20/special-issues",
        fixture_text("tandf_special_issues.html"),
    )
    r.add("https://www.tandfonline.com/journals/hjpr20/special-issues", "Forbidden", 403)
    r.add(
        "https://onlinelibrary.wiley.com/page/journal/17520606/homepage/call-for-papers",
        fixture_text("wiley_cfp.html"),
    )
    r.add(
        "https://onlinelibrary.wiley.com/page/journal/15455300/homepage/virtualissues",
        fixture_bytes("malformed.bin"),
    )
    r.add(
        "https://onlinelibrary.wiley.com/page/journal/10974679/homepage/call-for-papers",
        "Too many",
        429,
    )
    r.add(
        "https://link.springer.com/journal/10943/collections",
        fixture_text("springer_collections.html"),
    )
    r.add("https://journals.sagepub.com/page/jcc/call-for-papers", fixture_text("sage_home.html"))
    return r


def deps(
    router: Router,
    tg: TelegramMock | None = None,
    ollama_online: bool = True,
    clock: datetime = NOW,
) -> cli.Deps:
    return cli.Deps(
        http_transport=router.transport(),
        ollama_transport=ollama_transport(
            {"fit_score": 4, "summary": "Relevant to the profile. Mock model output."},
            online=ollama_online,
        ),
        telegram_transport=(tg or TelegramMock()).transport(),
        clock=lambda: clock,
        sleep=no_sleep,
    )


def frontmatter(path: Path) -> dict[str, Any]:
    text = path.read_text(encoding="utf-8")
    data = yaml.safe_load(text.split("---\n", 2)[1])
    assert isinstance(data, dict)
    return data


def vault(home: Path) -> Path:
    return home.parent / "vault"


def db_rows(home: Path, sql: str) -> list[tuple[Any, ...]]:
    con = sqlite3.connect(home.parent / "state" / "scanners.db")
    try:
        return [tuple(r) for r in con.execute(sql).fetchall()]
    finally:
        con.close()


def test_grants_end_to_end(home: Path) -> None:
    tg = TelegramMock()
    d = deps(grant_router(), tg)
    assert cli.main(["grants"], d) == 0
    digest = vault(home) / "Research" / "Grants" / "2026-12-10-grants.md"
    assert digest.is_file()
    md = digest.read_text(encoding="utf-8")
    fm = frontmatter(digest)
    assert fm["type"] == "grant-digest" and fm["timezone"] == "Asia/Qatar"
    assert fm["scoring"] == "ollama:secondbrain-summarizer"

    # verified fields straight from the (mock) sources
    assert "(https://www.grants.gov/search-results-detail/900001)" in md
    assert "03/15/2027" in md
    assert "Organizations both inside and outside the United States are eligible to apply." in md
    assert "Verify on source page" in md  # QRDI mock page has no deadline
    # expired and excluded items are gone
    assert "Expired Psychology Training Program" not in md
    assert "Mock Closed Scheme" not in md
    assert "rodent" not in md.lower()
    assert "evil" not in md
    assert int(fm["dropped_expired"]) >= 2
    # broken sources are reported, never fatal
    needing = set(fm["sources_needing_check"])
    assert {
        "qrdi_scientific_research",
        "hbku_thematic_research_grant",
        "qfi_research_calls",
        "templeton_calendar",
        "spencer_large",
        "spencer_small",
    } <= needing
    assert "grants_gov" not in needing and "wellcome_deadlines" not in needing
    assert "| HBKU" in md or "HBKU" in md.split("## Sources Needing Check")[1]

    # Telegram: summary + cards, only to the allowlisted chat, with the four buttons
    sent = tg.sent()
    assert sent and all(m["chat_id"] == 4242 for m in sent)
    cards = [m for m in sent if "reply_markup" in m]
    assert cards
    labels = [b["text"] for row in cards[0]["reply_markup"]["inline_keyboard"] for b in row]
    assert labels == ["Add to Kanban (High)", "Add to Kanban (Moderate)", "Bookmark", "Dismiss"]
    assert "Sources needing check" in sent[0]["text"]
    assert not any("MOCK-TOKEN" in line for line in d.out)

    # state: items stored, source health recorded, run logged
    assert db_rows(home, "SELECT COUNT(*) FROM items")[0][0] >= 5
    assert db_rows(home, "SELECT COUNT(*) FROM runs")[0][0] == 1
    fails = dict(db_rows(home, "SELECT source_id, consecutive_failures FROM source_health"))
    assert fails["hbku_thematic_research_grant"] == 1 and fails["grants_gov"] == 0


def test_grants_second_run_dedupes_then_closing_soon_alerts_once(home: Path) -> None:
    assert cli.main(["grants", "--no-telegram"], deps(grant_router())) == 0
    tg = TelegramMock()
    assert cli.main(["grants"], deps(grant_router(), tg)) == 0
    digest = vault(home) / "Research" / "Grants" / "2026-12-10-grants.md"
    fm = frontmatter(digest)
    assert fm["items"] == 0 and fm["new"] == 0
    assert int(fm["dropped_previously_seen"]) >= 5
    assert len([m for m in tg.sent() if "reply_markup" in m]) == 0

    # Feb 20, 2027 (Doha): grants.gov 900001 closes 03/15/2027 -> 23 days -> Closing Soon
    later = datetime(2027, 2, 20, 6, 0, tzinfo=UTC)
    assert cli.main(["grants", "--no-telegram"], deps(grant_router(), clock=later)) == 0
    d2 = vault(home) / "Research" / "Grants" / "2027-02-20-grants.md"
    fm2 = frontmatter(d2)
    assert fm2["closing_soon"] == 1 and fm2["new"] == 0
    assert "## Closing soon" in d2.read_text() and "900001" in d2.read_text()

    # the same alert is not repeated the next day
    next_day = datetime(2027, 2, 21, 6, 0, tzinfo=UTC)
    assert cli.main(["grants", "--no-telegram"], deps(grant_router(), clock=next_day)) == 0
    fm3 = frontmatter(vault(home) / "Research" / "Grants" / "2027-02-21-grants.md")
    assert fm3["closing_soon"] == 0 and fm3["items"] == 0


def test_dismissed_item_never_returns(home: Path) -> None:
    tg = TelegramMock()
    d = deps(grant_router(), tg)
    assert cli.main(["grants"], d) == 0
    settings = load_settings()
    bot = cli.make_bot(settings, d)
    row = db_rows(home, "SELECT item_id FROM items WHERE verified_url LIKE '%900001'")
    item_id = str(row[0][0])
    out = bot.handle_update(
        {
            "update_id": 9,
            "callback_query": {
                "id": "c",
                "data": f"dx:{item_id}",
                "from": {"id": 4242},
                "message": {"message_id": 1, "chat": {"id": 4242}},
            },
        }
    )
    assert out == "dismiss"
    bot.ctx.db.close()
    bot.client.close()
    later = datetime(2027, 2, 20, 6, 0, tzinfo=UTC)
    assert cli.main(["grants", "--no-telegram"], deps(grant_router(), clock=later)) == 0
    text = (vault(home) / "Research" / "Grants" / "2027-02-20-grants.md").read_text()
    assert "900001" not in text


def test_topic_scan_from_the_bot_writes_topic_digest(home: Path) -> None:
    tg = TelegramMock()
    d = deps(grant_router(), tg)
    bot = cli.make_bot(load_settings(), d)
    res = bot.handle_update(
        {
            "update_id": 1,
            "message": {
                "message_id": 1,
                "text": "/grants family",
                "from": {"id": 4242},
                "chat": {"id": 4242, "type": "private"},
            },
        }
    )
    bot.ctx.db.close()
    bot.client.close()
    assert res.startswith("grants:")
    digest = vault(home) / "Research" / "Grants" / "2026-12-10-grants-family.md"
    md = digest.read_text()
    assert frontmatter(digest)["topic"] == "family"
    assert "Religion, Family and Mental Health" in md
    assert "Mock Career Development Awards" not in md  # does not mention the topic


def test_cfps_end_to_end(home: Path) -> None:
    router = cfp_router()
    tg = TelegramMock()
    assert cli.main(["cfps"], deps(router, tg)) == 0
    digest = vault(home) / "Research" / "CFPs" / "2026-12-cfps.md"
    md = digest.read_text(encoding="utf-8")
    fm = frontmatter(digest)
    assert fm["type"] == "cfp-digest" and fm["date"] == "2026-12"
    assert router.urls().count(APA) == 1  # shared APA page fetched once for 7 journals
    for title in (
        "Mock: Islamic psychology and spiritually integrated psychotherapy",
        "Mock: Couples, faith communities and marital therapy",
        "Mock: Muslim mental health in Gulf universities",
        "Mock: Culturally adapted couple therapy",
        "Mock: Religion, health and the family",
    ):
        assert title in md, title
    for gone in (
        "Family resilience after migration",
        "Pilgrimage and wellbeing",
        "Closed issue on ritual",
        "Chaplaincy in crisis",
        "private equity",
    ):
        assert gone not in md, gone
    assert int(fm["dropped_expired"]) >= 4
    needing = set(fm["sources_needing_check"])
    assert {"hjpr", "ccpq", "famp", "jclp", "cpr", "ijir", "asm"} <= needing
    assert "rel" not in needing and "cmhr" not in needing
    assert "disallowed by robots.txt" in md
    # robots.txt refusal means the page itself was never requested
    assert not any("sciencedirect.com/journal" in u for u in router.urls())
    assert tg.sent() and all(m["chat_id"] == 4242 for m in tg.sent())


def test_ollama_offline_uses_keyword_fallback(home: Path) -> None:
    assert cli.main(["cfps", "--no-telegram"], deps(cfp_router(), ollama_online=False)) == 0
    digest = vault(home) / "Research" / "CFPs" / "2026-12-cfps.md"
    assert frontmatter(digest)["scoring"] == "keyword-fallback (Ollama offline)"
    assert "(keyword-fallback)" in digest.read_text()


def test_dry_run_writes_nothing(home: Path) -> None:
    tg = TelegramMock()
    d = deps(grant_router(), tg)
    assert cli.main(["--dry-run", "grants"], d) == 0
    assert not (vault(home) / "Research").exists()
    assert db_rows(home, "SELECT COUNT(*) FROM items")[0][0] == 0
    assert tg.calls == []
    printed = "\n".join(d.out)
    assert printed.startswith("---\n") and "## Sources Needing Check" in printed


def test_doctor_offline_and_online(home: Path) -> None:
    d = deps(Router())
    assert cli.main(["--doctor", "--offline"], d) == 0
    out = "\n".join(d.out)
    assert "TELEGRAM_BOT_TOKEN is set" in out and "MOCK-TOKEN" not in out
    assert "20 journals" in out

    router = grant_router()
    for k, v in cfp_router().routes.items():
        router.routes.setdefault(k, v)
    router.disallow_hosts.add("www.sciencedirect.com")
    tg = TelegramMock()
    d2 = deps(router, tg)
    code = cli.main(["--doctor"], d2)
    out2 = "\n".join(d2.out)
    assert code == 0, out2  # unreachable sources are warnings, not failures
    assert "Ollama reachable" in out2 and "Telegram bot reachable (@mock_work_bot)" in out2
    assert "grant:grants_gov reachable" in out2
    assert "grant:hbku_thematic_research_grant NEEDS CHECK (blocked (HTTP 403))" in out2
    assert "cfp:cpr NEEDS CHECK (disallowed by robots.txt)" in out2
    assert "disabled (template or unverified)" in out2
    assert "MOCK-TOKEN" not in out2
    assert cli.main(["status"], deps(Router())) == 0


def test_doctor_fails_without_secrets(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("TELEGRAM_BOT_TOKEN")
    monkeypatch.delenv("TELEGRAM_ALLOWED_USER_ID")
    d = deps(Router())
    assert cli.main(["doctor", "--offline"], d) == 1
    with pytest.raises(Exception, match="TELEGRAM_ALLOWED_USER_ID"):
        cli.make_bot(load_settings(), d)


def test_bad_config_exit_code(home: Path) -> None:
    (home / "config" / "settings.yaml").write_text("timezone: Europe/London\n")
    assert cli.main(["grants"], deps(Router())) == 2


def test_kind_enum_roundtrip() -> None:
    assert Kind("cfp") is Kind.CFP
