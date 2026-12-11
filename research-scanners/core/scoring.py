"""Relevance scoring.

The LLM layer is boxed in:
  * it only ever sees text that was fetched from the source;
  * it may only return {"fit_score": 1-5, "summary": "..."}; every other key is ignored;
  * URLs, explicit dates and money amounts are stripped from its summary, so it
    cannot introduce a link, a deadline or a funding figure;
  * its output is stored in a separate `Assessment`, never written into the frozen
    `VerifiedRecord` (title, verified_url, deadline_raw, scraped_at_utc).
If Ollama is unreachable or returns junk, a deterministic keyword scorer is used.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable
from typing import Any

import httpx

from .config import Profile
from .dates import DATE_RE
from .models import Assessment, VerifiedRecord

_URL_END = r"[^\s.,;:!?)\]'\"]"  # a URL never ends with sentence punctuation
URL_RE = re.compile(
    rf"(https?://\S*{_URL_END}|www\.\S*{_URL_END}|\b[\w.-]+\.(?:com|org|edu|gov|qa|uk)/(?:\S*{_URL_END})?)",
    re.I,
)
MONEY_RE = re.compile(
    r"((?:US\$|\$|£|€|QAR|QR|USD|GBP|EUR)\s?\d(?:[\d,]*\d)?(?:\.\d+)?"
    r"(?:\s?(?:k|m|million|thousand)\b)?"
    r"|\d(?:[\d,]*\d)?(?:\.\d+)?\s?(?:(?:k|m|million|thousand)\s)?"
    r"(?:USD|QAR|GBP|EUR|dollars|riyals|pounds)\b)",
    re.I,
)
SENTENCE_RE = re.compile(r"(?<=[.!?])\s+")


def _contains(hay: str, needle: str) -> int:
    return len(re.findall(rf"(?<![\w-]){re.escape(needle)}(?![\w-])", hay))


def is_excluded(record: VerifiedRecord, profile: Profile) -> bool:
    hay = f"{record.title}\n{record.page_text}".lower()
    return any(_contains(hay, ex) for ex in profile.exclusions)


def matches_topic(record: VerifiedRecord, topic: str | None) -> bool:
    if not topic:
        return True
    hay = f"{record.title}\n{record.page_text}".lower()
    t = topic.lower().strip()
    if t in hay:
        return True
    words = [w for w in re.findall(r"[\w-]+", t) if len(w) >= 3]
    return bool(words) and all(w in hay for w in words)


def sanitize_summary(text: str, max_sentences: int = 2, max_chars: int = 420) -> str:
    s = re.sub(r"\s+", " ", str(text)).strip()
    s = URL_RE.sub("[link removed]", s)
    s = DATE_RE.sub("[see deadline field]", s)
    s = MONEY_RE.sub("[see source for amounts]", s)
    sentences = [x for x in SENTENCE_RE.split(s) if x]
    s = " ".join(sentences[:max_sentences])
    if len(s) > max_chars:
        s = s[: max_chars - 1].rstrip() + "…"
    return s


def sanitize_llm_output(raw: Any) -> tuple[int, str] | None:
    """Accept only a dict with an integer-like fit_score and a string summary."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            return None
    if not isinstance(raw, dict):
        return None
    score_raw = raw.get("fit_score")
    summary = raw.get("summary")
    if isinstance(score_raw, bool) or not isinstance(summary, str) or not summary.strip():
        return None
    try:
        score = round(float(score_raw))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    score = max(1, min(5, score))
    clean = sanitize_summary(summary)
    return (score, clean) if clean else None


class KeywordScorer:
    def __init__(self, profile: Profile) -> None:
        self.profile = profile

    def theme_hits(self, record: VerifiedRecord) -> dict[str, int]:
        title = record.title.lower()
        body = record.page_text.lower()
        hits: dict[str, int] = {}
        for theme in self.profile.themes:
            n = 0
            for kw in theme.keywords:
                n += 2 * _contains(title, kw) + min(3, _contains(body, kw))
            if n:
                hits[theme.label] = n * theme.weight
        return hits

    def assess(self, record: VerifiedRecord, topic: str | None = None) -> Assessment:
        hits = self.theme_hits(record)
        total = sum(hits.values())
        if topic and matches_topic(record, topic):
            total += self.profile.saturation // 3
        score = 1 + round(4 * min(1.0, total / max(1, self.profile.saturation)))
        if hits:
            top = sorted(hits, key=lambda k: hits[k], reverse=True)[:3]
            summary = (
                f"Keyword match on: {', '.join(top)}. "
                "Scored by the offline keyword fallback, so read the source page to judge fit."
            )
        else:
            summary = (
                "No profile keywords found in the fetched text. "
                "Scored by the offline keyword fallback."
            )
        return Assessment(score, summary, "keyword-fallback")


class OllamaScorer:
    def __init__(
        self,
        url: str,
        model: str,
        profile: Profile,
        timeout: float = 120.0,
        max_input_chars: int = 6000,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.url = url.rstrip("/")
        self.model = model
        self.profile = profile
        self.max_input_chars = max_input_chars
        self.client = httpx.Client(timeout=httpx.Timeout(timeout), transport=transport)

    def available(self) -> bool:
        try:
            r = self.client.get(f"{self.url}/api/tags", timeout=5.0)
        except httpx.HTTPError:
            return False
        if r.status_code != 200:
            return False
        try:
            names = {m.get("name", "") for m in r.json().get("models", [])}
        except (ValueError, AttributeError):
            return False
        base = self.model.split(":")[0]
        return any(n == self.model or n.split(":")[0] == base for n in names)

    def prompt(self, record: VerifiedRecord, topic: str | None) -> str:
        text = record.page_text[: self.max_input_chars]
        focus = f"\nThe user asked specifically about: {topic}\n" if topic else ""
        themes = "; ".join(t.label for t in self.profile.themes)
        return (
            "You rate how well a funding call or journal call for papers fits a researcher.\n"
            f"Researcher profile: {self.profile.summary}\nThemes: {themes}\n{focus}"
            "Use ONLY the fetched source text below. Do not state deadlines, URLs, eligibility "
            "rules or funding amounts; those are handled elsewhere.\n"
            'Reply with JSON only: {"fit_score": <integer 1-5>, "summary": "<exactly two '
            'sentences on why it does or does not fit>"}\n\n'
            f"TITLE: {record.title}\nSOURCE: {record.source_name}\n"
            f"FETCHED TEXT:\n<<<\n{text}\n>>>"
        )

    def assess(self, record: VerifiedRecord, topic: str | None = None) -> Assessment | None:
        body = {
            "model": self.model,
            "prompt": self.prompt(record, topic),
            "stream": False,
            "think": False,
            "format": {
                "type": "object",
                "properties": {
                    "fit_score": {"type": "integer", "minimum": 1, "maximum": 5},
                    "summary": {"type": "string"},
                },
                "required": ["fit_score", "summary"],
            },
            "options": {"temperature": 0},
        }
        try:
            r = self.client.post(f"{self.url}/api/generate", json=body)
        except httpx.HTTPError:
            return None
        if r.status_code != 200:
            return None
        try:
            payload = r.json()
        except ValueError:
            return None
        parsed = sanitize_llm_output(payload.get("response") if isinstance(payload, dict) else None)
        if parsed is None:
            return None
        return Assessment(parsed[0], parsed[1], f"ollama:{self.model}")

    def close(self) -> None:
        self.client.close()


class RelevanceScorer:
    """Ollama first, keyword fallback per item (and for the whole run if Ollama is down)."""

    def __init__(self, keyword: KeywordScorer, ollama: OllamaScorer | None) -> None:
        self.keyword = keyword
        self.ollama = ollama
        self.ollama_up = bool(ollama and ollama.available())
        self.fallbacks = 0

    def assess(self, record: VerifiedRecord, topic: str | None = None) -> Assessment:
        if self.ollama_up and self.ollama is not None:
            a = self.ollama.assess(record, topic)
            if a is not None:
                return a
            self.fallbacks += 1
        return self.keyword.assess(record, topic)

    def assess_all(
        self, records: Iterable[VerifiedRecord], topic: str | None = None
    ) -> list[tuple[VerifiedRecord, Assessment]]:
        return [(r, self.assess(r, topic)) for r in records]

    @property
    def mode(self) -> str:
        if self.ollama_up and self.ollama is not None:
            return f"ollama:{self.ollama.model}"
        return "keyword-fallback (Ollama offline)"

    def close(self) -> None:
        if self.ollama is not None:
            self.ollama.close()
