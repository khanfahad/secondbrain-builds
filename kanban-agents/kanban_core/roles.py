"""Per-role permissions. Each agent declares its role; every model call and tool use is
checked against this table. Prompt files repeat ``allowed_backends`` in their
frontmatter and a test keeps the two in sync."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

Role = Literal[
    "gatekeeper", "clinical_airgap", "kanban_comms", "research_memory", "rule_synthesizer"
]
Backend = Literal["local", "cloud"]


class PermissionDenied(PermissionError):
    pass


@dataclass(frozen=True)
class RolePolicy:
    role: Role
    backends: frozenset[Backend]
    tools: frozenset[str]


POLICIES: dict[Role, RolePolicy] = {
    "gatekeeper": RolePolicy("gatekeeper", frozenset({"local"}), frozenset({"read_inbox_item"})),
    "clinical_airgap": RolePolicy(
        "clinical_airgap", frozenset({"local"}), frozenset({"write_clinical_hold"})
    ),
    "kanban_comms": RolePolicy(
        "kanban_comms",
        frozenset({"local", "cloud"}),
        frozenset({"read_rules", "read_voice_profile", "read_people"}),
    ),
    "research_memory": RolePolicy(
        "research_memory", frozenset({"local"}), frozenset({"read_vault", "read_zotero"})
    ),
    "rule_synthesizer": RolePolicy(
        "rule_synthesizer", frozenset({"local"}), frozenset({"read_decision_log", "read_rules"})
    ),
}


def require_backend(role: Role, backend: Backend) -> None:
    if backend not in POLICIES[role].backends:
        raise PermissionDenied(f"role {role!r} may not use the {backend} backend")


def require_tool(role: Role, tool: str) -> None:
    if tool not in POLICIES[role].tools:
        raise PermissionDenied(f"role {role!r} may not use tool {tool!r}")
