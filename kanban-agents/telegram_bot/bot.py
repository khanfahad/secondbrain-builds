"""The Work approval bot.

* Hard-allowlisted: only updates whose sender id equals ``TELEGRAM_ALLOWED_USER_ID``
  in a private chat with that same id are handled. Everything else is dropped
  silently (no reply, so the bot doesn't reveal itself) and counted.
* Every button press is MAC-checked, turned into signed action tokens, and run by
  the deterministic executor. The bot itself writes nothing.
* It refuses to start with a token equal to ``TELEGRAM_FAMILY_BOT_TOKEN``.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from typing import Any

from executor.runner import Executor, ExecutorRejection, mark_rule_proposal_rejected
from executor.tokens import sign_action
from kanban_core.models import TIER_LETTERS, TriageProposal
from kanban_core.phi import PHIBlocked
from kanban_core.state import StateStore
from obsidian.decision_log import REASON_PRESETS
from telegram_bot.callbacks import BadCallback, Callback, CallbackCodec
from telegram_bot.client import TelegramClient, TelegramError
from telegram_bot.render import OutboundGuard, draft_keyboard, reason_keyboard

log = logging.getLogger("kanban_agents.bot")

HELP = (
    "Work triage bot. I only send metadata alerts and wait for your buttons. "
    "Nothing is ever sent on your behalf: replies become drafts you send yourself."
)


class BotConfigError(RuntimeError):
    pass


def check_bot_separation(work_token: str, family_token: str) -> None:
    """The work bot must be a different bot from the family bot, not just a different
    secret: the part before ':' is the bot's numeric id."""
    if not family_token:
        return
    if work_token == family_token or work_token.split(":", 1)[0] == family_token.split(":", 1)[0]:
        raise BotConfigError("TELEGRAM_WORK_BOT_TOKEN must be a different bot from the family bot")


@dataclass
class WorkBot:
    client: TelegramClient
    allowed_user_id: int
    signing_key: str
    executor: Executor
    state: StateStore
    codec: CallbackCodec
    guard: OutboundGuard
    ttl_s: int = 3600
    unauthorized_updates: int = 0

    # ------------------------------------------------------------- plumbing
    def _authorized(self, user: dict[str, Any] | None, chat: dict[str, Any] | None) -> bool:
        if not user or user.get("is_bot") or user.get("id") != self.allowed_user_id:
            return False
        return chat is None or (
            chat.get("type") == "private" and chat.get("id") == self.allowed_user_id
        )

    def _run(self, action: str, params: dict[str, Any], pid: str) -> str:
        token = sign_action(self.signing_key, action, params, pid, ttl_s=self.ttl_s)
        return self.executor.execute(token).detail

    def _say(self, text: str, keyboard: list[list[dict[str, str]]] | None = None) -> None:
        self.client.send_message(self.allowed_user_id, self.guard.check(text), keyboard)

    def handle_update(self, update: dict[str, Any]) -> None:
        if "callback_query" in update:
            self._on_callback(update["callback_query"])
        elif "message" in update:
            self._on_message(update["message"])

    # -------------------------------------------------------------- messages
    def _on_message(self, msg: dict[str, Any]) -> None:
        if not self._authorized(msg.get("from"), msg.get("chat")):
            self.unauthorized_updates += 1
            log.warning("ignored message from a non-allowlisted user")
            return
        text = str(msg.get("text") or "").strip()
        pending = self.state.get_kv("pending_reason")
        if pending and pending.get("awaiting_text") and text and not text.startswith("/"):
            self._complete(pending, reason_code="other", reason_text=text[:500])
            return
        self._say(HELP)

    # ------------------------------------------------------------- callbacks
    def _on_callback(self, cq: dict[str, Any]) -> None:
        chat = (cq.get("message") or {}).get("chat")
        if not self._authorized(cq.get("from"), chat):
            self.unauthorized_updates += 1
            log.warning("ignored button press from a non-allowlisted user")
            return
        cq_id = str(cq.get("id", ""))
        try:
            cb = self.codec.decode(str(cq.get("data", "")))
        except BadCallback:
            self.client.answer_callback(cq_id, "That button isn't valid.")
            return
        try:
            note = self._dispatch(cb)
        except ExecutorRejection as exc:
            note = f"Not done ({exc.code})."
        except PHIBlocked:
            note = "Withheld by the privacy filter. Check on the Mac."
        self.client.answer_callback(cq_id, note)

    def _dispatch(self, cb: Callback) -> str:
        if cb.op in ("rd", "rx"):
            return self._rule_diff(cb)
        p = self.state.get_proposal(cb.proposal_id)
        if p is None:
            return "Unknown item."
        handlers = {
            "ap": self._approve,
            "ct": self._change_tier,
            "rj": self._reject,
            "rs": self._reason,
            "vd": self._view_draft,
            "ds": self._stage_draft,
        }
        return handlers[cb.op](p, cb)

    def _approve(self, p: TriageProposal, cb: Callback) -> str:
        if p.status != "pending":
            return f"Already {p.status}."
        self._run(
            "move_kanban_card",
            {"proposal_id": p.proposal_id, "tier": p.tier, "origin": "approval"},
            p.proposal_id,
        )
        self._run(
            "log_override", {"proposal_id": p.proposal_id, "decision": "approve"}, p.proposal_id
        )
        msg = f"Approved: filed in {p.tier}."
        if p.draft_reply and p.source == "mail":
            self._run("create_mail_draft_stub", {"proposal_id": p.proposal_id}, p.proposal_id)
            msg += " Draft staged (not sent)."
        self._say("✅ " + msg)
        return msg

    def _change_tier(self, p: TriageProposal, cb: Callback) -> str:
        if p.status not in ("pending", "auto_filed"):
            return f"Already {p.status}."
        tier = TIER_LETTERS.get(cb.arg)
        if tier is None:
            return "Unknown tier."
        if tier == p.tier and p.status == "pending":
            return self._approve(p, cb)
        if tier == p.tier:
            return f"Already in {tier}."
        self.state.set_kv(
            "pending_reason",
            {
                "pid": p.proposal_id,
                "decision": "override",
                "final_tier": tier,
                "awaiting_text": False,
            },
        )
        self._say(
            f"Moving to {tier}. Why? (helps the rules learn)",
            reason_keyboard(self.codec, p.proposal_id),
        )
        return "Pick a reason."

    def _reject(self, p: TriageProposal, cb: Callback) -> str:
        if p.status not in ("pending", "auto_filed"):
            return f"Already {p.status}."
        self.state.set_kv(
            "pending_reason",
            {
                "pid": p.proposal_id,
                "decision": "reject",
                "final_tier": None,
                "awaiting_text": False,
            },
        )
        self._say("Rejecting this proposal. Why?", reason_keyboard(self.codec, p.proposal_id))
        return "Pick a reason."

    def _reason(self, p: TriageProposal, cb: Callback) -> str:
        pending = self.state.get_kv("pending_reason")
        if not pending or pending.get("pid") != p.proposal_id:
            return "No change waiting for a reason."
        if cb.arg == "other":
            pending["awaiting_text"] = True
            self.state.set_kv("pending_reason", pending)
            self._say("Type your reason as a message.")
            return "Waiting for your reason."
        code = None if cb.arg == "skip" else cb.arg
        if code is not None and code not in REASON_PRESETS:
            return "Unknown reason."
        return self._complete(pending, reason_code=code, reason_text=None)

    def _complete(
        self, pending: dict[str, Any], *, reason_code: str | None, reason_text: str | None
    ) -> str:
        pid = str(pending["pid"])
        p = self.state.get_proposal(pid)
        self.state.set_kv("pending_reason", None)
        if p is None:
            return "Unknown item."
        if pending["decision"] == "override":
            tier = pending["final_tier"]
            self._run(
                "move_kanban_card", {"proposal_id": pid, "tier": tier, "origin": "override"}, pid
            )
            self._run(
                "log_override",
                {
                    "proposal_id": pid,
                    "decision": "override",
                    "final_tier": tier,
                    "reason_code": reason_code,
                    "reason_text": reason_text,
                },
                pid,
            )
            msg = f"Moved to {tier} and logged your reason."
            kb = draft_keyboard(self.codec, pid) if p.draft_reply and p.source == "mail" else None
            self._say("↪️ " + msg, kb)
            return msg
        self._run(
            "log_override",
            {
                "proposal_id": pid,
                "decision": "reject",
                "reason_code": reason_code,
                "reason_text": reason_text,
            },
            pid,
        )
        self._say("🗑 Rejected and logged.")
        return "Rejected."

    def _view_draft(self, p: TriageProposal, cb: Callback) -> str:
        if not p.draft_reply:
            return "No draft for this item."
        kb = (
            draft_keyboard(self.codec, p.proposal_id)
            if p.source == "mail" and not p.draft_staged
            else None
        )
        self._say(f"Draft reply (not sent):\n\n{p.draft_reply}", kb)
        return "Draft shown."

    def _stage_draft(self, p: TriageProposal, cb: Callback) -> str:
        if p.draft_staged:
            return "Draft already staged."
        detail = self._run("create_mail_draft_stub", {"proposal_id": p.proposal_id}, p.proposal_id)
        self._say("📥 Draft staged. Open it in Mail, edit, and send it yourself.")
        return detail

    def _rule_diff(self, cb: Callback) -> str:
        rp = self.state.get_rule_proposal(cb.proposal_id)
        if rp is None or rp.status != "pending":
            return "Nothing to apply."
        if cb.op == "rx":
            mark_rule_proposal_rejected(self.state, rp.proposal_id)
            self._say("Rule changes rejected; nothing was changed.")
            return "Rejected."
        self._run(
            "apply_rule_diff",
            {"rule_proposal_id": rp.proposal_id, "new_sha256": rp.new_sha256},
            rp.proposal_id,
        )
        self._say("✅ priority-rules.md updated.")
        return "Applied."

    # ------------------------------------------------------------------ loop
    def poll_forever(self, *, stop_after: int | None = None) -> None:
        offset = self.state.get_kv("telegram_offset")
        handled = 0
        while stop_after is None or handled < stop_after:
            try:
                updates = self.client.get_updates(offset)
            except TelegramError as exc:
                log.warning("polling failed: %s", exc)
                time.sleep(5)
                continue
            for upd in updates:
                offset = int(upd.get("update_id", 0)) + 1
                self.state.set_kv("telegram_offset", offset)
                try:
                    self.handle_update(upd)
                except (TelegramError, PHIBlocked) as exc:
                    log.warning("update not handled: %s", type(exc).__name__)
                handled += 1
