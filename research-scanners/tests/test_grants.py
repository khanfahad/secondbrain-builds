import json
from datetime import date
from pathlib import Path

from conftest import NOW, Router, fixture_bytes, fixture_text
from core.dates import doha_today, utc_iso
from core.http import PoliteFetcher
from core.models import VERIFY, Kind, Status
from core.scoring import KeywordScorer, RelevanceScorer
from core.state import StateDB
from helpers import profile
from scanners.common import RecordFactory, finalize
from scanners.grants import scan_source

API = "https://api.example.org/v1/api/search2"


def factory(sid: str = "src") -> RecordFactory:
    return RecordFactory(Kind.GRANT, sid, "Mock Funder", utc_iso(NOW), doha_today(NOW))


def fetcher(r: Router) -> PoliteFetcher:
    return PoliteFetcher("T/1", min_delay=0, transport=r.transport(), sleep=lambda _: None)


def kw_scorer() -> RelevanceScorer:
    return RelevanceScorer(KeywordScorer(profile()), None)


def gg_src(**kw: object) -> dict[str, object]:
    return {
        "id": "grants_gov",
        "name": "Grants.gov",
        "type": "grants_gov_api",
        "url": API,
        "keywords": ["psychology"],
        **kw,
    }


def test_grants_gov_api_records_are_verified_fields_only() -> None:
    r = Router().add(API, fixture_text("grants_gov_search2.json"), method="POST")
    res = scan_source(gg_src(), fetcher(r), factory("grants_gov"), None)
    assert res.ok
    by_title = {x.title: x for x in res.records}
    assert len(res.records) == 3  # unsafe "../../evil" id skipped
    ok = by_title["Mock: Research on Religion, Family and Mental Health in Diverse Communities"]
    assert ok.verified_url == "https://www.grants.gov/search-results-detail/900001"
    assert ok.deadline_date == date(2027, 3, 15) and ok.deadline_raw == "03/15/2027"
    assert ok.eligibility_raw == VERIFY
    assert ok.scraped_at_utc == "2026-12-10T07:00:00Z"
    forecast = by_title["Mock: Forecasted Higher Education Student Wellbeing Grants"]
    assert forecast.deadline_raw == VERIFY and forecast.deadline_date is None
    assert all("evil" not in x.verified_url for x in res.records)
    body = json.loads(r.calls[-1].content)
    assert body["eligibilities"] == "99|25"  # international-eligibility filter is sent


def test_grants_gov_topic_overrides_keywords() -> None:
    r = Router().add(API, fixture_text("grants_gov_search2.json"), method="POST")
    scan_source(gg_src(keywords=["a", "b"]), fetcher(r), factory(), "family therapy")
    posts = [c for c in r.calls if c.method == "POST"]
    assert len(posts) == 1 and json.loads(posts[0].content)["keyword"] == "family therapy"


def test_grants_gov_bad_json_and_http_errors_do_not_raise() -> None:
    r = Router().add(API, "{not json", method="POST")
    res = scan_source(gg_src(), fetcher(r), factory(), None)
    assert not res.ok and "unexpected API response" in res.error
    r2 = Router().add(API, "denied", 403, method="POST")
    res2 = scan_source(gg_src(), fetcher(r2), factory(), None)
    assert not res2.ok and res2.http_status == 403


def test_html_page_extracts_deadline_and_eligibility_sentence() -> None:
    url = "https://example.org/mock/templeton"
    r = Router().add(url, fixture_text("templeton_page.html"))
    src = {"id": "t", "name": "Templeton", "type": "html_page", "url": url}
    res = scan_source(src, fetcher(r), factory("t"), None)
    assert res.ok and len(res.records) == 1
    rec = res.records[0]
    assert rec.title == "Apply for a Grant (MOCK FIXTURE)"
    assert rec.verified_url == url
    assert rec.deadline_date == date(2027, 8, 14)
    assert "eligible to apply" in rec.eligibility_raw


def test_html_page_without_deadline_says_verify() -> None:
    url = "https://example.org/mock/qrdi"
    r = Router().add(url, fixture_text("qrdi_program.html"))
    res = scan_source(
        {"id": "q", "name": "QRDI", "type": "html_page", "url": url}, fetcher(r), factory("q"), None
    )
    assert res.records[0].deadline_raw == VERIFY
    assert res.records[0].eligibility_raw == VERIFY


def test_html_table_and_list_and_rss() -> None:
    t_url, l_url, f_url = (
        "https://example.org/mock/wt",
        "https://example.org/mock/aw",
        "https://example.org/mock/f",
    )
    r = (
        Router()
        .add(t_url, fixture_text("wellcome_table.html"))
        .add(l_url, fixture_text("apa_awards_list.html"))
        .add(f_url, fixture_text("funder_feed.xml"))
    )
    f = fetcher(r)
    table = scan_source(
        {
            "id": "w",
            "name": "W",
            "type": "html_table",
            "url": t_url,
            "title_col": 0,
            "deadline_col": 2,
        },
        f,
        factory("w"),
        None,
    )
    assert table.ok and len(table.records) == 3
    career = next(x for x in table.records if "Career" in x.title)
    assert career.deadline_date == date(2027, 5, 12)
    assert career.verified_url == "https://example.org/mock/wellcome/career"
    lst = scan_source(
        {
            "id": "a",
            "name": "A",
            "type": "html_list",
            "url": l_url,
            "item_selector": "a[href*='/about/awards/']",
        },
        f,
        factory("a"),
        None,
    )
    assert lst.ok and len(lst.records) == 3
    assert all(x.verified_url.startswith("https://example.org/about/awards/") for x in lst.records)
    rss = scan_source({"id": "r", "name": "R", "type": "rss", "url": f_url}, f, factory("r"), None)
    assert rss.ok and {x.deadline_date for x in rss.records} == {date(2027, 6, 1), date(2025, 6, 1)}


def test_resilience_403_404_malformed_and_structure_change() -> None:
    base = "https://example.org/mock/"
    r = (
        Router()
        .add(base + "403", "nope", 403)
        .add(base + "bin", fixture_bytes("malformed.bin"))
        .add(base + "redesign", fixture_text("apa_structure_changed.html"))
    )
    f = fetcher(r)
    cases = {
        "403": ({"type": "html_page"}, "blocked"),
        "404": ({"type": "html_page"}, "not found"),
        "bin": ({"type": "html_page"}, "non-HTML"),
        "redesign": ({"type": "html_list", "item_selector": "li.call"}, "structure changed"),
    }
    for path, (extra, needle) in cases.items():
        src = {"id": path, "name": path, "url": base + path, **extra}
        res = scan_source(src, f, factory(path), None)
        assert not res.ok, path
        assert needle in res.error, (path, res.error)


def test_finalize_drops_expired_and_excluded_and_sets_status(tmp_path: Path) -> None:
    t_url, l_url = "https://example.org/mock/wt", "https://example.org/mock/aw"
    r = (
        Router()
        .add(t_url, fixture_text("wellcome_table.html"))
        .add(l_url, fixture_text("apa_awards_list.html"))
    )
    f = fetcher(r)
    sources = [
        scan_source(
            {
                "id": "w",
                "name": "W",
                "type": "html_table",
                "url": t_url,
                "title_col": 0,
                "deadline_col": 2,
            },
            f,
            factory("w"),
            None,
        ),
        scan_source(
            {
                "id": "a",
                "name": "A",
                "type": "html_list",
                "url": l_url,
                "item_selector": "a[href*='/about/awards/']",
            },
            f,
            factory("a"),
            None,
        ),
    ]
    db = StateDB(tmp_path / "s.db")
    res = finalize(Kind.GRANT, sources, profile(), kw_scorer(), db, NOW, 30)
    titles = [s.record.title for s in res.items]
    assert "Mock Closed Scheme" not in titles  # 1 February 2026: expired
    assert res.dropped_expired == 1
    assert not any("rodent" in t.lower() for t in titles)
    assert res.dropped_excluded == 1
    assert all(s.status is Status.NEW for s in res.items)  # nothing within 30 days
    assert len(res.items) == 4
    db.close()
