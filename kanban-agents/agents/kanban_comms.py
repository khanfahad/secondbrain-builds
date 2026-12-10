"""Kanban / comms agent: tier, next step and a draft reply in the user's voice.

Only accepts a ``ClearedItem``. Uses the escalation router (local unless the
Gatekeeper rated the item ``cloud_escalate`` and cloud is enabled and the outgoing
text passes the PHI scan). The draft is never sent; it becomes a draft stub only
after an explicit Telegram approval.
"""

from __future__ import annotations

import secrets
from dataclasses import dataclass, field
from typing import Final

from pydantic import ValidationError

from agents.schemas import TriageLLMOutput, json_schema
from kanban_core.llm import LLMError
from kanban_core.models import ClearedItem, Mode, TriageProposal
from kanban_core.phi import PHIScanner
from kanban_core.prompts import Prompt, load_prompt
from kanban_core.roles import require_tool
from kanban_core.router import EscalationRouter
from obsidian.people import PersonContext, load_people, lookup
from obsidian.rules import Rule, RulesSpec
from obsidian.vault import VaultLayout, read_optional

ROLE: Final = "kanban_comms"
REPLYABLE_SOURCES = frozenset({"mail", "messages", "whatsapp"})
CONTEXT_CHARS = 6_000


class TriageFailed(RuntimeError):
    pass


def rules_summary(spec: RulesSpec) -> str:
    lines = []
    for r in sorted(spec.rules, key=lambda r: (r.priority, r.id)):
        lines.append(f"- {r.id} -> {r.tier} ({r.calibration.mode}): {r.description}")
    return "\n".join(lines) or "(no rules yet)"


def _person_text(p: PersonContext | None) -> str:
    if p is None:
        return "(no People note matches this sender)"
    parts = [f"note: [[{p.note}]]"]
    for label, val in (
        ("role", p.role),
        ("organization", p.organization),
        ("relationship", p.relationship),
        ("default tier", p.default_tier or ""),
        ("response style", p.response_style),
    ):
        if val:
            parts.append(f"{label}: {val}")
    return "; ".join(parts)


@dataclass
class KanbanComms:
    router: EscalationRouter
    layout: VaultLayout
    scanner: PHIScanner
    prompt: Prompt | None = None
    _people: list[PersonContext] | None = field(default=None, repr=False)

    def __post_init__(self) -> None:
        if self.prompt is None:
            self.prompt = load_prompt("kanban_comms")

    def _voice_context(self) -> tuple[str, str, str]:
        require_tool(ROLE, "read_voice_profile")
        voice = read_optional(self.layout.voice_profile)[:CONTEXT_CHARS] or "(not imported yet)"
        patterns = (
            read_optional(self.layout.response_patterns)[:CONTEXT_CHARS] or "(not imported yet)"
        )
        legacy = read_optional(self.layout.v1_dir / "triage-rules.md")[:CONTEXT_CHARS] or "(none)"
        return voice, patterns, legacy

    def _people_list(self) -> list[PersonContext]:
        if self._people is None:
            require_tool(ROLE, "read_people")
            self._people = load_people(self.layout.people)
        return self._people

    def triage(
        self,
        item: ClearedItem,
        spec: RulesSpec,
        *,
        mode_for: dict[str, Mode] | None = None,
        related: list[str] | None = None,
    ) -> TriageProposal:
        if not isinstance(item, ClearedItem) or item.clearance != "non_clinical":
            raise PermissionError("kanban_comms only handles Gatekeeper-cleared items")
        require_tool(ROLE, "read_rules")
        rule: Rule | None = spec.match(item)
        voice, patterns, legacy = self._voice_context()
        person = lookup(self._people_list(), item.sender, item.sender_address)
        assert self.prompt is not None
        system, user = self.prompt.render(
            voice_profile=voice,
            response_patterns=patterns,
            legacy_triage=legacy,
            rules_summary=rules_summary(spec),
            matched_rule=f"{rule.id} -> {rule.tier}" if rule else "none",
            person_context=_person_text(person),
            related=", ".join(related or []) or "none",
            source=item.source,
            sender=item.sender or (item.sender_address or "unknown"),
            subject=item.subject,
            received_at=item.received_at.isoformat(),
            body=item.body[:12_000],
        )
        try:
            raw, backend = self.router.generate_json(
                ROLE, item, system, user, json_schema(TriageLLMOutput)
            )
            out = TriageLLMOutput.model_validate(raw)
        except (LLMError, ValidationError) as exc:
            raise TriageFailed(type(exc).__name__) from exc

        tier = (
            rule.tier
            if rule
            else (person.default_tier if person and person.default_tier else out.tier)
        )
        mode: Mode = (mode_for or {}).get(rule.id, "calibrating") if rule else "calibrating"
        draft = out.draft_reply if item.source in REPLYABLE_SOURCES else None
        if draft is not None and (not draft.strip() or self.scanner.scan_text(draft)):
            draft = None  # never stage a draft that trips the PHI scanner
        return TriageProposal(
            proposal_id=secrets.token_hex(6),
            ref=item.ref,
            source=item.source,
            sender=item.sender,
            sender_address=item.sender_address,
            subject=item.subject[:300],
            tier=tier,
            llm_tier=out.tier,
            rationale=out.rationale,
            next_step=out.next_step,
            draft_reply=draft,
            matched_rule_id=rule.id if rule else None,
            confidence=out.confidence,
            mode=mode,
            related=list(related or []),
            backend=backend,
        )
