"""Kanban card text for a proposal. Metadata only: never the item body."""

from __future__ import annotations

from kanban_core.models import TriageProposal


def card_text(p: TriageProposal) -> str:
    who = p.sender or (p.sender_address or "unknown sender")
    parts = [f"**{p.subject or '(no subject)'}** · {who}", f"Next: {p.next_step}"]
    if p.related:
        parts.append("See: " + ", ".join(p.related))
    return "\n".join(parts)
