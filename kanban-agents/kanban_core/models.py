"""Shared data models (Pydantic v2) used across agents, executor and bot."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Tier = Literal["urgent", "high", "moderate", "low"]
TIERS: tuple[Tier, ...] = ("urgent", "high", "moderate", "low")
TIER_LETTERS: dict[str, Tier] = {"U": "urgent", "H": "high", "M": "moderate", "L": "low"}

Source = Literal["mail", "messages", "whatsapp", "calendar", "manual"]
Complexity = Literal["local", "cloud_escalate"]
Mode = Literal["calibrating", "autonomous"]


def utcnow() -> datetime:
    return datetime.now(UTC)


def short_hash(*parts: str, length: int = 12) -> str:
    h = hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()
    return h[:length]


class InboxItem(BaseModel):
    """One incoming item, exactly as an intake source produced it. May contain PHI."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    item_id: str = Field(min_length=1, max_length=512)
    source: Source
    sender: str = Field(default="", max_length=512)
    sender_address: str | None = Field(default=None, max_length=512)
    subject: str = Field(default="", max_length=2000)
    body: str = Field(default="", max_length=200_000)
    received_at: datetime = Field(default_factory=utcnow)
    tags: tuple[str, ...] = ()
    thread_ref: str | None = None

    @property
    def ref(self) -> str:
        """Opaque reference. Safe to show anywhere: a hash, never content."""
        return short_hash(self.source, self.item_id)


class ClearedItem(BaseModel):
    """An item the Gatekeeper cleared as non-clinical. Only this type may reach the
    router, Obsidian or Telegram."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    clearance: Literal["non_clinical"] = "non_clinical"
    ref: str
    item_id: str
    source: Source
    sender: str
    sender_address: str | None
    subject: str
    body: str
    received_at: datetime
    tags: tuple[str, ...] = ()
    thread_ref: str | None = None
    complexity: Complexity = "local"

    @property
    def sender_domain(self) -> str | None:
        addr = self.sender_address or ""
        return addr.rsplit("@", 1)[1].lower() if "@" in addr else None


class TriageProposal(BaseModel):
    """What the Kanban/Comms agent proposes for one cleared item."""

    model_config = ConfigDict(extra="forbid")

    proposal_id: str
    ref: str
    source: Source
    sender: str
    sender_address: str | None
    subject: str
    tier: Tier
    llm_tier: Tier | None = None
    rationale: str
    next_step: str
    draft_reply: str | None = None
    matched_rule_id: str | None = None
    confidence: float = Field(ge=0.0, le=1.0)
    mode: Mode = "calibrating"
    related: list[str] = Field(default_factory=list)
    backend: Literal["local", "cloud"] = "local"
    created_at: datetime = Field(default_factory=utcnow)
    status: Literal["pending", "approved", "overridden", "rejected", "auto_filed"] = "pending"
    final_tier: Tier | None = None
    draft_staged: bool = False


class AlertMetadata(BaseModel):
    """Everything a Telegram alert may show. There is deliberately no body field."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    proposal_id: str
    sender: str = Field(max_length=80)
    subject: str = Field(max_length=120)
    proposed_tier: Tier
    proposed_action: str = Field(max_length=200)
    mode: Mode
    has_draft: bool


class ClinicalHoldRecord(BaseModel):
    """Local-only record of a held clinical item. Never written to the vault."""

    model_config = ConfigDict(extra="forbid")

    ref: str
    source: Source
    item_id: str
    received_at: datetime
    held_at: datetime = Field(default_factory=utcnow)
    reasons: list[str]
    proposed_tier: Tier | None = None
    proposed_next_step: str | None = None


class ClinicalAlert(BaseModel):
    """The only thing Telegram ever learns about a clinical item."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    ref: str
    proposed_tier: Tier | None = None
