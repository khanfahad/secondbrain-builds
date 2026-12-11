"""Outbound alerts to the one allowed user. Metadata only; every text passes the
``OutboundGuard`` first. If a proposal alert trips the guard, a reduced alert with
only the opaque ref and tier is sent instead."""

from __future__ import annotations

from dataclasses import dataclass

from kanban_core.models import ClinicalAlert, TriageProposal
from kanban_core.phi import PHIBlocked
from kanban_core.state import RuleDiffProposal
from telegram_bot.callbacks import CallbackCodec
from telegram_bot.client import TelegramClient
from telegram_bot.render import (
    OutboundGuard,
    alert_metadata,
    clinical_text,
    proposal_keyboard,
    proposal_text,
    rule_diff_keyboard,
    rule_diff_text,
)


@dataclass
class Notifier:
    client: TelegramClient
    chat_id: int
    codec: CallbackCodec
    guard: OutboundGuard

    def proposal(self, p: TriageProposal) -> None:
        m = alert_metadata(p)
        try:
            text = self.guard.check(proposal_text(m))
        except PHIBlocked:
            text = (
                f"New item (ref {p.ref}) proposed for {p.tier}. Details were withheld by the "
                "privacy filter; check the Kanban board on the Mac."
            )
            m = m.model_copy(update={"has_draft": False})
        self.client.send_message(self.chat_id, text, proposal_keyboard(self.codec, m))

    def clinical(self, alert: ClinicalAlert) -> None:
        self.client.send_message(self.chat_id, self.guard.check(clinical_text(alert)))

    def rule_diff(self, rp: RuleDiffProposal) -> None:
        text = rule_diff_text(rp.proposal_id, rp.summary, rp.changes)
        try:
            text = self.guard.check(text)
        except PHIBlocked:
            text = f"🧭 Proposed rule changes (ref {rp.proposal_id}). Review the diff on the Mac."
        self.client.send_message(self.chat_id, text, rule_diff_keyboard(self.codec, rp.proposal_id))

    def info(self, text: str) -> None:
        self.client.send_message(self.chat_id, self.guard.check(text))
