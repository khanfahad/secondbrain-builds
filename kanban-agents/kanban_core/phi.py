"""Deterministic clinical / PHI scanner.

This is the hard floor of the privacy boundary. It runs before any model sees an
item and again on anything about to leave for a cloud API or Telegram. It returns
*category codes only* (for example ``kw:patient`` or ``pattern:ssn``), never the
matched text, so its output is safe to log.

It is deliberately over-inclusive: a false positive keeps an item local, which is
the safe direction. The bare word "clinical" is *not* a trigger on its own, so that
academic mail about clinical psychology programmes, journals or societies is not
all held; phrases like "clinical notes" or "clinical record" are. Add your own
trigger words with ``CLINICAL_KEYWORDS`` and your practice's mail domains with
``CLINICAL_SENDER_DOMAINS``; the local model catches the semantic cases.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field

CLINICAL_TAGS = frozenset({"clinical", "phi", "patient", "hipaa", "client-care"})

DEFAULT_KEYWORDS: tuple[str, ...] = (
    "patient",
    "patients",
    "phi",
    "hipaa",
    "protected health",
    "clinical note",
    "clinical notes",
    "clinical record",
    "clinical records",
    "clinical information",
    "clinical file",
    "clinical case",
    "clinical documentation",
    "case notes",
    "client file",
    "client record",
    "client records",
    "client chart",
    "session note",
    "session notes",
    "progress note",
    "progress notes",
    "psychotherapy note",
    "treatment plan",
    "intake assessment",
    "intake form",
    "diagnosis",
    "diagnosed",
    "differential dx",
    "medical record",
    "health record",
    "mrn",
    "date of birth",
    "dob",
    "prescription",
    "medication",
    "dosage",
    "suicidal",
    "self-harm",
    "risk assessment",
    "safety plan",
    "phq-9",
    "gad-7",
    "superbill",
    "prior authorization",
    "insurance id",
    "member id",
    "release of information",
    "subpoena",
    "therapy session",
    "counseling session",
    "case consultation",
)

PATTERNS: dict[str, re.Pattern[str]] = {
    "ssn": re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),
    "icd10_mental": re.compile(r"\bF\d{2}\.\d{1,2}\b"),
    "mrn_like": re.compile(r"\b(?:mrn|chart)\s*[#:]?\s*\d{4,}\b", re.IGNORECASE),
    "dob_like": re.compile(
        r"\b(?:dob|d\.o\.b\.?|born)\s*[:\-]?\s*\d{1,4}[/\-.]\d{1,2}[/\-.]\d{1,4}\b", re.IGNORECASE
    ),
}


def _kw_regex(words: Iterable[str]) -> re.Pattern[str]:
    alts = sorted({w.strip().lower() for w in words if w.strip()}, key=len, reverse=True)
    escaped = [re.escape(a).replace(r"\ ", r"[\s_-]+") for a in alts]
    return re.compile(r"(?<![a-z0-9])(" + "|".join(escaped) + r")(?![a-z0-9])", re.IGNORECASE)


@dataclass(frozen=True)
class PHIScanner:
    extra_keywords: tuple[str, ...] = ()
    clinical_sender_domains: tuple[str, ...] = ()
    _regex: re.Pattern[str] = field(init=False, repr=False, compare=False)

    def __post_init__(self) -> None:
        object.__setattr__(self, "_regex", _kw_regex(DEFAULT_KEYWORDS + self.extra_keywords))

    def scan_text(self, text: str) -> list[str]:
        """Return sorted category codes found in ``text`` (empty list means clean)."""
        hits: set[str] = set()
        for m in self._regex.finditer(text or ""):
            hits.add("kw:" + re.sub(r"[\s_-]+", " ", m.group(1).lower()))
        for name, pat in PATTERNS.items():
            if pat.search(text or ""):
                hits.add("pattern:" + name)
        return sorted(hits)

    def scan_tags(self, tags: Iterable[str]) -> list[str]:
        return sorted("tag:" + t.lower() for t in tags if t.lower() in CLINICAL_TAGS)

    def scan_sender(self, address: str | None) -> list[str]:
        if not address or "@" not in address:
            return []
        domain = address.rsplit("@", 1)[1].lower()
        for d in self.clinical_sender_domains:
            if domain == d or domain.endswith("." + d):
                return ["domain:clinical-sender"]
        return []

    def scan_fields(
        self,
        *,
        sender: str = "",
        sender_address: str | None = None,
        subject: str = "",
        body: str = "",
        tags: Iterable[str] = (),
    ) -> list[str]:
        hits = set(self.scan_tags(tags))
        hits.update(self.scan_sender(sender_address))
        for text in (sender, sender_address or "", subject, body):
            hits.update(self.scan_text(text))
        return sorted(hits)


class PHIBlocked(RuntimeError):
    """Raised when text bound for a cloud API, Obsidian or Telegram trips the scanner."""

    def __init__(self, destination: str, categories: list[str]) -> None:
        self.destination = destination
        self.categories = categories
        super().__init__(f"blocked outbound content to {destination}: {', '.join(categories)}")
