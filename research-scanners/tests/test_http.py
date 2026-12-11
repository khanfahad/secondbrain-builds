import httpx

from conftest import Router
from core.http import PoliteFetcher, classify_status

SLEEPS: list[float] = []


def fetcher(router: Router, max_retries: int = 2) -> PoliteFetcher:
    SLEEPS.clear()
    return PoliteFetcher(
        "TestAgent/1.0",
        min_delay=0,
        max_retries=max_retries,
        transport=router.transport(),
        sleep=SLEEPS.append,
    )


def test_user_agent_and_success() -> None:
    r = Router().add("https://example.org/a", "<html><body>hi</body></html>")
    f = fetcher(r)
    res = f.get("https://example.org/a")
    assert res.ok and res.status == 200 and "hi" in res.text
    assert r.calls[-1].headers["User-Agent"] == "TestAgent/1.0"


def test_blocked_and_missing_are_classified_not_raised() -> None:
    r = Router().add("https://example.org/403", "no", 403).add("https://example.org/429", "x", 429)
    f = fetcher(r)
    assert f.get("https://example.org/403").error == classify_status(403)
    assert "blocked" in classify_status(403).lower()
    assert f.get("https://example.org/429").status == 429
    res404 = f.get("https://example.org/missing")
    assert not res404.ok and res404.status == 404


def test_robots_txt_disallow_is_respected() -> None:
    r = Router(disallow_hosts={"blocked.example.org"})
    r.add("https://blocked.example.org/page", "<html>secret</html>")
    res = fetcher(r).get("https://blocked.example.org/page")
    assert not res.ok and "robots.txt" in res.error
    assert "https://blocked.example.org/page" not in r.urls()


def test_retries_5xx_then_succeeds() -> None:
    r = Router()
    r.sequences[("GET", "https://example.org/flaky")] = [(503, "busy"), (200, "<html>ok</html>")]
    f = fetcher(r, max_retries=2)
    res = f.get("https://example.org/flaky")
    assert res.ok
    assert SLEEPS


def test_network_error_and_timeout_become_errors() -> None:
    r = Router()
    r.raise_for["https://example.org/down"] = httpx.ConnectError
    r.raise_for["https://example.org/slow"] = httpx.ReadTimeout
    f = fetcher(r, max_retries=1)
    assert "network error" in f.get("https://example.org/down").error
    assert f.get("https://example.org/slow").error == "timeout"


def test_invalid_url_is_rejected() -> None:
    assert "invalid URL" in fetcher(Router()).get("ftp://example.org/x").error


def test_per_host_throttle_sleeps_between_hits() -> None:
    r = Router().add("https://example.org/1", "a").add("https://example.org/2", "b")
    clock = iter([0.0, 0.0, 0.5, 0.5, 1.0, 1.0, 2.0, 2.0])
    sleeps: list[float] = []
    f = PoliteFetcher(
        "T/1",
        min_delay=3.0,
        transport=r.transport(),
        sleep=sleeps.append,
        clock=lambda: next(clock),
        respect_robots=False,
    )
    f.get("https://example.org/1")
    f.get("https://example.org/2")
    assert sleeps and sleeps[0] > 0
