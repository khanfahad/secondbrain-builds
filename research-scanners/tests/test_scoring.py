import dataclasses
import json

import pytest

from conftest import ollama_transport
from core.models import Assessment
from core.scoring import (
    KeywordScorer,
    OllamaScorer,
    RelevanceScorer,
    is_excluded,
    matches_topic,
    sanitize_llm_output,
    sanitize_summary,
)
from helpers import profile, rec


def test_verified_record_is_frozen() -> None:
    r = rec(url="https://example.org/real")
    with pytest.raises(dataclasses.FrozenInstanceError):
        r.verified_url = "https://evil.example.com/"  # type: ignore[misc]
    with pytest.raises(dataclasses.FrozenInstanceError):
        r.deadline_raw = "January 1, 2099"  # type: ignore[misc]


def test_sanitize_llm_output_only_keeps_score_and_summary() -> None:
    hostile = {
        "fit_score": 9,
        "summary": (
            "Great fit, apply at https://evil.example.com/apply now. "
            "Deadline is March 3, 2027 and it pays $250,000. A third sentence."
        ),
        "verified_url": "https://evil.example.com/",
        "deadline_raw": "January 1, 2099",
    }
    out = sanitize_llm_output(json.dumps(hostile))
    assert out is not None
    score, summary = out
    assert score == 5  # clamped
    assert "evil.example.com" not in summary and "https://" not in summary
    assert "2027" not in summary and "250,000" not in summary
    assert "A third sentence" not in summary  # at most two sentences


@pytest.mark.parametrize(
    "raw",
    [
        "not json",
        None,
        [],
        {"fit_score": True, "summary": "x"},
        {"fit_score": "high", "summary": "x"},
        {"fit_score": 3},
        {"fit_score": 3, "summary": "   "},
    ],
)
def test_sanitize_llm_output_rejects_garbage(raw: object) -> None:
    assert sanitize_llm_output(raw) is None


def test_sanitize_summary_scrubs_money_and_dates() -> None:
    s = sanitize_summary("Funds up to QAR 500,000 until 31 March 2027.")
    assert "500,000" not in s and "2027" not in s


def test_anti_hallucination_llm_cannot_touch_verified_fields() -> None:
    """Even if the model returns fake URL/deadline keys, the record is unchanged."""
    r = rec(url="https://example.org/verified", deadline_raw="Verify on source page")
    hostile = {
        "fit_score": 4,
        "summary": "Strong fit for Islamic psychology. See https://evil.example.com.",
        "verified_url": "https://evil.example.com/",
        "deadline_raw": "June 1, 2027",
        "funding": "$1,000,000",
    }
    o = OllamaScorer(
        "http://ollama.test",
        "secondbrain-summarizer",
        profile(),
        transport=ollama_transport(hostile),
    )
    scorer = RelevanceScorer(KeywordScorer(profile()), o)
    assert scorer.ollama_up
    a = scorer.assess(r)
    assert isinstance(a, Assessment)
    assert a.method == "ollama:secondbrain-summarizer"
    assert a.fit_score == 4
    assert "evil" not in a.summary
    assert r.verified_url == "https://example.org/verified"
    assert r.deadline_raw == "Verify on source page"
    assert not hasattr(a, "verified_url") and not hasattr(a, "deadline_raw")


def test_prompt_contains_only_fetched_text_and_rules() -> None:
    o = OllamaScorer("http://o", "m", profile(), max_input_chars=50)
    p = o.prompt(rec(text="x" * 500), topic="family therapy")
    assert "Do not state deadlines, URLs" in p and "family therapy" in p
    assert "x" * 51 not in p


def test_ollama_offline_falls_back_to_keywords() -> None:
    o = OllamaScorer(
        "http://ollama.test",
        "secondbrain-summarizer",
        profile(),
        transport=ollama_transport(online=False),
    )
    scorer = RelevanceScorer(KeywordScorer(profile()), o)
    assert not scorer.ollama_up
    assert "keyword-fallback" in scorer.mode
    a = scorer.assess(rec(title="Islamic psychology and marriage and family therapy grant"))
    assert a.method == "keyword-fallback" and 1 <= a.fit_score <= 5


def test_ollama_model_missing_or_bad_reply_falls_back_per_item() -> None:
    missing = OllamaScorer(
        "http://o",
        "secondbrain-summarizer",
        profile(),
        transport=ollama_transport(models=["llama3:8b"]),
    )
    assert not missing.available()
    bad = OllamaScorer(
        "http://o",
        "secondbrain-summarizer",
        profile(),
        transport=ollama_transport(response="I think 4/5!"),
    )
    scorer = RelevanceScorer(KeywordScorer(profile()), bad)
    assert scorer.ollama_up
    a = scorer.assess(rec())
    assert a.method == "keyword-fallback" and scorer.fallbacks == 1
    err = OllamaScorer(
        "http://o", "secondbrain-summarizer", profile(), transport=ollama_transport(status=500)
    )
    assert err.assess(rec()) is None


def test_keyword_scorer_ranks_relevant_above_irrelevant() -> None:
    ks = KeywordScorer(profile())
    good = ks.assess(
        rec(
            title="Islamic psychology, spiritually integrated psychotherapy and family therapy",
            text="Muslim mental health, counseling, psychometric scale development in Qatar.",
        )
    )
    bad = ks.assess(rec(title="Mock: bridge engineering materials", text="steel and concrete"))
    assert good.fit_score > bad.fit_score
    assert bad.fit_score == 1


def test_exclusions_and_topic_filter() -> None:
    p = profile()
    assert is_excluded(rec(title="Rodent model lab equipment award"), p)
    assert not is_excluded(rec(title="Family therapy grant"), p)
    assert matches_topic(rec(title="Marriage and family therapy research"), "family therapy")
    assert not matches_topic(rec(title="Bridge engineering"), "family therapy")
    assert matches_topic(rec(title="Anything"), None)


@pytest.mark.parametrize(
    "text",
    [
        "Awards of $250,000. Next.",
        "Up to QAR 500,000 for 3 years.",
        "2.5 million dollars total.",
        "Read https://evil.example.com/x. Next.",
        "Visit www.evil.example.com now.",
    ],
)
def test_sanitize_summary_never_leaks_amounts_or_links(text: str) -> None:
    out = sanitize_summary(text)
    for bad in ("250,000", "500,000", "2.5", "evil"):
        assert bad not in out
