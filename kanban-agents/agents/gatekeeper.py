"""Local Gatekeeper: the first thing every item meets.

* Deterministic scan first (tags, sender domains, keywords, patterns). A hit makes
  the item clinical and the model cannot undo it.
* Then the local Ollama model may add a clinical flag and rates complexity.
* If the local model is unavailable the item is *held* (not processed) and retried
  next run; it is never waved through.
* Only non-clinical items become ``ClearedItem``; clinical items yield nothing that
  carries sender, subject or body.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from pydantic import ValidationError

from agents.schemas import GatekeeperLLMOutput, GatekeeperVerdict, json_schema
from kanban_core.llm import LLMBackend, LLMError
from kanban_core.models import ClearedItem, InboxItem
from kanban_core.phi import PHIScanner
from kanban_core.prompts import Prompt, load_prompt
from kanban_core.roles import require_backend, require_tool

ROLE: Final = "gatekeeper"
BODY_CHARS_FOR_MODEL = 12_000
LONG_ITEM_CHARS = 8_000


class GatekeeperUnavailable(RuntimeError):
    """The local model could not classify the item; hold it and retry later."""


@dataclass
class Gatekeeper:
    llm: LLMBackend
    scanner: PHIScanner
    prompt: Prompt | None = None

    def __post_init__(self) -> None:
        if self.llm.kind != "local":
            raise PermissionError("the Gatekeeper may only use a local model")
        require_backend(ROLE, "local")
        if self.prompt is None:
            self.prompt = load_prompt("gatekeeper")

    def assess(self, item: InboxItem) -> GatekeeperVerdict:
        require_tool(ROLE, "read_inbox_item")
        reasons = set(
            self.scanner.scan_fields(
                sender=item.sender,
                sender_address=item.sender_address,
                subject=item.subject,
                body=item.body,
                tags=item.tags,
            )
        )
        if reasons:
            # Clinical on deterministic grounds. The model can't overrule this, so skip it.
            return GatekeeperVerdict(
                ref=item.ref,
                clinical=True,
                reasons=tuple(sorted(reasons)),
                complexity="local",
                llm_used=False,
            )
        assert self.prompt is not None
        system, user = self.prompt.render(
            source=item.source,
            sender=item.sender,
            subject=item.subject,
            tags=", ".join(item.tags) or "none",
            body=item.body[:BODY_CHARS_FOR_MODEL],
        )
        try:
            raw = self.llm.generate_json(system, user, json_schema(GatekeeperLLMOutput))
            out = GatekeeperLLMOutput.model_validate(raw)
        except (LLMError, ValidationError) as exc:
            raise GatekeeperUnavailable(type(exc).__name__) from exc
        if out.phi_risk:
            reasons.add("llm:phi-risk")
            reasons.update(
                "llm:" + c.strip().lower()[:32] for c in out.risk_categories if c.strip()
            )
        clinical = bool(reasons)
        complexity = out.complexity
        if not clinical and len(item.body) > LONG_ITEM_CHARS:
            complexity = "cloud_escalate"
        if clinical:
            complexity = "local"
        return GatekeeperVerdict(
            ref=item.ref,
            clinical=clinical,
            reasons=tuple(sorted(reasons)),
            complexity=complexity,
            llm_used=True,
        )

    @staticmethod
    def clear(item: InboxItem, verdict: GatekeeperVerdict) -> ClearedItem:
        """Build the only object downstream agents may receive. Refuses clinical items."""
        if verdict.clinical or verdict.ref != item.ref:
            raise PermissionError("clinical or mismatched items cannot be cleared")
        return ClearedItem(
            ref=item.ref,
            item_id=item.item_id,
            source=item.source,
            sender=item.sender,
            sender_address=item.sender_address,
            subject=item.subject,
            body=item.body,
            received_at=item.received_at,
            tags=item.tags,
            thread_ref=item.thread_ref,
            complexity=verdict.complexity,
        )
