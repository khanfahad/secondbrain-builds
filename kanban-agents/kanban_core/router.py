"""Escalation router: local Ollama by default, a cloud model only when every gate agrees.

Gates for a cloud call, all required:
  1. the item is a ``ClearedItem`` (the Gatekeeper said non-clinical),
  2. the Gatekeeper rated it ``cloud_escalate``,
  3. the role's policy allows the cloud backend,
  4. ``ALLOW_CLOUD_ESCALATION=1`` and a cloud client is configured,
  5. the final outgoing text passes the PHI scanner.
If gate 5 fails the call silently falls back to local; it never goes out.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from kanban_core.llm import LLMBackend
from kanban_core.models import ClearedItem
from kanban_core.phi import PHIScanner
from kanban_core.roles import POLICIES, Role, require_backend


class RouterRefused(RuntimeError):
    pass


@dataclass
class RouterStats:
    local_calls: int = 0
    cloud_calls: int = 0
    cloud_blocked: int = 0


@dataclass
class EscalationRouter:
    local: LLMBackend
    cloud: LLMBackend | None
    allow_cloud: bool
    scanner: PHIScanner
    stats: RouterStats = field(default_factory=RouterStats)

    def __post_init__(self) -> None:
        if self.local.kind != "local":
            raise RouterRefused("the local backend must be a local model")
        if self.cloud is not None and self.cloud.kind != "cloud":
            raise RouterRefused("the cloud slot must hold a cloud client")

    def generate_json(
        self,
        role: Role,
        item: ClearedItem,
        system: str,
        prompt: str,
        schema: dict[str, Any],
    ) -> tuple[dict[str, Any], Literal["local", "cloud"]]:
        if not isinstance(item, ClearedItem) or item.clearance != "non_clinical":
            raise RouterRefused("only Gatekeeper-cleared items may be routed")
        wants_cloud = (
            item.complexity == "cloud_escalate"
            and "cloud" in POLICIES[role].backends
            and self.allow_cloud
            and self.cloud is not None
        )
        if wants_cloud and self.cloud is not None:
            hits = self.scanner.scan_text(system + "\n" + prompt)
            if hits:
                self.stats.cloud_blocked += 1
            else:
                require_backend(role, "cloud")
                self.stats.cloud_calls += 1
                return self.cloud.generate_json(system, prompt, schema), "cloud"
        require_backend(role, "local")
        self.stats.local_calls += 1
        return self.local.generate_json(system, prompt, schema), "local"
