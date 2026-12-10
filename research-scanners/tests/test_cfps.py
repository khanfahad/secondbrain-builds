from datetime import date

import pytest
from bs4 import BeautifulSoup

from conftest import NOW, fixture_bytes, fixture_text
from core.dates import doha_today, utc_iso
from core.http import FetchResult
from core.models import Kind
from scanners.cfps import StructureChanged, adapt_apa, scan_journal

APA = "https://www.apa.org/pubs/journals/resources/calls-for-papers"


def factory(jid: str = "j"):  # type: ignore[no-untyped-def]
    from scanners.common import RecordFactory

    return RecordFactory(Kind.CFP, jid, "Mock Journal", utc_iso(NOW), doha_today(NOW))


def ok(text: str, url: str = "https://example.org/mock/page") -> FetchResult:
    return FetchResult(url, 200, text, final_url=url)


def test_apa_adapter_picks_only_the_matching_journal() -> None:
    soup = BeautifulSoup(fixture_text("apa_calls_for_papers.html"), "html.parser")
    recs, closed = adapt_apa(
        soup,
        APA,
        {
            "name": "Psychology of Religion and Spirituality",
            "match": "Psychology of Religion and Spirituality",
        },
        factory(),
    )
    assert [r.title for r in recs] == [
        "Mock: Islamic psychology and spiritually integrated psychotherapy"
    ]
    assert recs[0].deadline_date == date(2027, 4, 15)
    assert recs[0].verified_url == "https://example.org/mock/apa/rel/islamic-psychology"
    assert closed == 1  # "This call is closed for submissions."


def test_apa_adapter_family_journal_earliest_future_deadline() -> None:
    soup = BeautifulSoup(fixture_text("apa_calls_for_papers.html"), "html.parser")
    recs, _ = adapt_apa(
        soup, APA, {"name": "JFP", "match": "Journal of Family Psychology"}, factory()
    )
    by_url = {r.verified_url: r for r in recs}
    couples = by_url["https://example.org/mock/apa/fam/couples-faith"]
    assert couples.deadline_date == date(2027, 1, 20)  # LOI date, the earliest open one
    expired = by_url["https://example.org/mock/apa/fam/expired-family-resilience"]
    assert expired.deadline_date == date(2026, 3, 1)  # kept here; finalize() drops it


def test_apa_journal_absent_returns_empty_not_error() -> None:
    sr, _ = scan_journal(
        {
            "id": "amp",
            "name": "American Psychologist",
            "publisher": "APA",
            "adapter": "apa",
            "url": APA,
            "match": "American Psychologist",
        },
        ok(fixture_text("apa_calls_for_papers.html"), APA),
        factory("amp"),
    )
    assert sr.ok and sr.records == []


def test_apa_structure_change_is_reported() -> None:
    soup = BeautifulSoup(fixture_text("apa_structure_changed.html"), "html.parser")
    with pytest.raises(StructureChanged):
        adapt_apa(soup, APA, {"name": "x", "match": "Journal of Family Psychology"}, factory())
    sr, _ = scan_journal(
        {
            "id": "fam",
            "name": "JFP",
            "publisher": "APA",
            "adapter": "apa",
            "url": APA,
            "match": "Journal of Family Psychology",
        },
        ok(fixture_text("apa_structure_changed.html"), APA),
        factory("fam"),
    )
    assert not sr.ok and "no journal headings" in sr.error


@pytest.mark.parametrize(
    ("adapter", "fixture", "url_part", "deadline", "closed"),
    [
        ("tandf", "tandf_special_issues.html", "muslim-mental-health-gulf", date(2027, 3, 31), 0),
        ("springer", "springer_collections.html", "abc123", date(2027, 9, 30), 1),
        ("wiley", "wiley_cfp.html", "cultural-couple-therapy", date(2027, 5, 1), 0),
        ("sage", "sage_home.html", "call-for-papers-measurement", date(2027, 8, 1), 0),
        ("elsevier", "elsevier_cfp.html", "special-issue/10ABC", date(2027, 2, 20), 0),
    ],
)
def test_publisher_adapters(
    adapter: str, fixture: str, url_part: str, deadline: date, closed: int
) -> None:
    j = {
        "id": adapter,
        "name": "Mock",
        "publisher": adapter,
        "adapter": adapter,
        "url": "https://example.org/mock/",
    }
    sr, n_closed = scan_journal(j, ok(fixture_text(fixture)), factory(adapter))
    assert sr.ok, sr.error
    match = [r for r in sr.records if url_part in r.verified_url]
    assert len(match) == 1
    assert match[0].deadline_date == deadline
    assert match[0].verified_url.startswith("https://example.org/mock/")
    assert n_closed == closed
    assert not any("about" in r.verified_url or "toc/current" in r.verified_url for r in sr.records)


def test_tandf_titles_come_from_heading_not_link_label() -> None:
    j = {
        "id": "t",
        "name": "T",
        "publisher": "T&F",
        "adapter": "tandf",
        "url": "https://example.org/mock/",
    }
    sr, _ = scan_journal(j, ok(fixture_text("tandf_special_issues.html")), factory("t"))
    titles = {r.title for r in sr.records}
    assert "Mock: Muslim mental health in Gulf universities" in titles
    assert "Mock: Pilgrimage and wellbeing" in titles  # expired; dropped later by finalize


@pytest.mark.parametrize(
    ("res", "needle"),
    [
        (FetchResult("u", 403, error="blocked (HTTP 403)"), "blocked"),
        (FetchResult("u", 429, error="rate-limited (HTTP 429)"), "rate-limited"),
        (FetchResult("u", 404, error="not found (HTTP 404): page moved?"), "not found"),
        (FetchResult("u", None, error="disallowed by robots.txt"), "robots"),
    ],
)
def test_http_failures_become_health_entries(res: FetchResult, needle: str) -> None:
    j = {"id": "x", "name": "X", "publisher": "P", "adapter": "wiley", "url": "u"}
    sr, _ = scan_journal(j, res, factory("x"))
    assert not sr.ok and needle in sr.error and sr.records == []


def test_malformed_and_unknown_adapter() -> None:
    j = {"id": "x", "name": "X", "publisher": "P", "adapter": "sage", "url": "u"}
    bad = FetchResult("u", 200, fixture_bytes("malformed.bin").decode("latin-1"))
    sr, _ = scan_journal(j, bad, factory("x"))
    assert not sr.ok and ("HTML" in sr.error or "malformed" in sr.error)
    j2 = {**j, "adapter": "nope"}
    sr2, _ = scan_journal(j2, ok(fixture_text("sage_home.html")), factory("x"))
    assert not sr2.ok and "unknown adapter" in sr2.error


def test_rss_adapter_filters_to_calls() -> None:
    feed = """<?xml version="1.0"?><rss version="2.0"><channel><title>MOCK</title>
    <item><title>Call for papers: Mock faith and families</title>
    <link>https://example.org/mock/rss/cfp1</link>
    <description>Manuscripts due 1 July 2027.</description></item>
    <item><title>Mock regular article</title><link>https://example.org/mock/rss/a1</link></item>
    </channel></rss>"""
    j = {
        "id": "r",
        "name": "R",
        "publisher": "P",
        "adapter": "rss",
        "url": "https://example.org/mock/rss",
    }
    sr, _ = scan_journal(j, ok(feed), factory("r"))
    assert sr.ok and [r.verified_url for r in sr.records] == ["https://example.org/mock/rss/cfp1"]
    assert sr.records[0].deadline_date == date(2027, 7, 1)
