"""Alert text and inline keyboards. Alerts are built only from ``AlertMetadata`` /
``ClinicalAlert``, which have no body field, and every outgoing text is PHI-scanned
again before it is sent."""

from __future__ import annotations

from kanban_core.models import AlertMetadata, ClinicalAlert, TriageProposal
from kanban_core.phi import PHIBlocked, PHIScanner
from obsidian.decision_log import REASON_PRESETS
from telegram_bot.callbacks import CallbackCodec

Keyboard = list[list[dict[str, str]]]

TIER_EMOJI = {"urgent": "🔴", "high": "🟠", "moderate": "🟡", "low": "⚪"}


def _clip(s: str, n: int) -> str:
    s = " ".join(s.split())
    return s if len(s) <= n else s[: n - 1] + "…"


def alert_metadata(p: TriageProposal) -> AlertMetadata:
    return AlertMetadata(
        proposal_id=p.proposal_id,
        sender=_clip(p.sender or (p.sender_address or "unknown"), 80),
        subject=_clip(p.subject or "(no subject)", 120),
        proposed_tier=p.tier,
        proposed_action=_clip(p.next_step, 200),
        mode=p.mode,
        has_draft=bool(p.draft_reply),
    )


def proposal_text(m: AlertMetadata) -> str:
    head = (
        "Filed automatically (graduated rule)" if m.mode == "autonomous" else "New item to triage"
    )
    lines = [
        f"{TIER_EMOJI[m.proposed_tier]} {head}",
        f"From: {m.sender}",
        f"Subject: {m.subject}",
        f"Proposed tier: {m.proposed_tier}",
        f"Proposed action: {m.proposed_action}",
    ]
    if m.has_draft:
        lines.append("A draft reply is ready (not sent).")
    return "\n".join(lines)


def proposal_keyboard(codec: CallbackCodec, m: AlertMetadata) -> Keyboard:
    pid = m.proposal_id
    rows: Keyboard = []
    if m.mode != "autonomous":
        rows.append([{"text": "✅ Approve", "callback_data": codec.encode("ap", pid)}])
    rows.append(
        [
            {"text": f"Tier {letter}", "callback_data": codec.encode("ct", pid, letter)}
            for letter in ("U", "H", "M", "L")
        ]
    )
    last = [{"text": "❌ Reject + reason", "callback_data": codec.encode("rj", pid)}]
    if m.has_draft:
        last.append({"text": "📝 View Draft", "callback_data": codec.encode("vd", pid)})
    rows.append(last)
    return rows


def reason_keyboard(codec: CallbackCodec, pid: str) -> Keyboard:
    rows = [
        [{"text": label, "callback_data": codec.encode("rs", pid, code)}]
        for code, label in REASON_PRESETS.items()
    ]
    rows.append([{"text": "Skip reason", "callback_data": codec.encode("rs", pid, "skip")}])
    return rows


def draft_keyboard(codec: CallbackCodec, pid: str) -> Keyboard:
    return [
        [{"text": "📥 Stage as Mail draft (won't send)", "callback_data": codec.encode("ds", pid)}]
    ]


def clinical_text(a: ClinicalAlert) -> str:
    tier = f" Suggested tier: {a.proposed_tier}." if a.proposed_tier else ""
    return (
        f"🔒 A sensitive item is held locally on the Mac mini (ref {a.ref}).{tier}\n"
        "Nothing about it was sent to the cloud, Obsidian or this chat. Review it on the Mac."
    )


def rule_diff_text(pid: str, summary: str, changes: list[str]) -> str:
    body = "\n".join(f"• {c}" for c in changes[:10])
    return f"🧭 Proposed rule changes (ref {pid})\n{_clip(summary, 500)}\n\n{body}"


def rule_diff_keyboard(codec: CallbackCodec, pid: str) -> Keyboard:
    return [
        [
            {"text": "✅ Apply changes", "callback_data": codec.encode("rd", pid)},
            {"text": "❌ Reject", "callback_data": codec.encode("rx", pid)},
        ]
    ]


class OutboundGuard:
    """Last check on every Telegram text: no PHI categories, no forbidden strings."""

    def __init__(self, scanner: PHIScanner) -> None:
        self.scanner = scanner

    def check(self, text: str, *, forbidden: tuple[str, ...] = ()) -> str:
        hits = self.scanner.scan_text(text)
        if hits:
            raise PHIBlocked("telegram", hits)
        for f in forbidden:
            if f and f in text:
                raise PHIBlocked("telegram", ["forbidden-content"])
        return text
