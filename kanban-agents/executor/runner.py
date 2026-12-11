"""Deterministic non-AI executor.

Zero model calls: this package never imports a model client, an agent or a prompt
(a test enforces that). It runs exactly four allowlisted actions, each only from a
correctly signed, unexpired, never-before-seen token:

    move_kanban_card        file or move an agent card on the 4-tier board
    create_mail_draft_stub  stage an unsent draft (file or macuse draft adapter)
    log_override            record approve / override / reject + update streaks
    apply_rule_diff         write an approved priority-rules.md proposal

Any action that sends anything (``send_email``, ``send_message`` and every other
``send*`` / forward / reply-send variant) is refused at the code level *before*
signature checks, so even a validly signed send can never run.

Order of checks for every token:
    1. hard send-block  2. allowlist  3. signature  4. expiry  5. typed params
    6. replay (nonce)   7. clinical registry  8. dispatch
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from calibration.engine import CalibrationEngine
from executor.macuse_adapters import MailDraftAdapter
from executor.tokens import ActionToken, verify_signature
from kanban_core.cards import card_text
from kanban_core.models import Tier, TriageProposal, utcnow
from kanban_core.phi import PHIScanner
from kanban_core.state import StateStore, clinical_refs
from obsidian.atomic import atomic_write_text, file_lock, read_exact
from obsidian.decision_log import DecisionEntry, DecisionLog
from obsidian.kanban import KanbanStore
from obsidian.rules import RulesStore, parse_rules, sha256_text

ALLOWED_ACTIONS = frozenset(
    {"move_kanban_card", "create_mail_draft_stub", "log_override", "apply_rule_diff"}
)
HARD_BLOCKED_ACTIONS = frozenset(
    {
        "send_email",
        "send_message",
        "send_mail",
        "send_imessage",
        "send_whatsapp",
        "send_sms",
        "send_draft",
        "reply_email",
        "reply_all",
        "forward_email",
        "post_message",
    }
)


class ExecutorRejection(Exception):
    code = "rejected"


class AutoSendBlocked(ExecutorRejection):
    code = "auto_send_blocked"


class ActionNotAllowed(ExecutorRejection):
    code = "not_allowlisted"


class UnsignedPayload(ExecutorRejection):
    code = "unsigned"


class InvalidSignature(ExecutorRejection):
    code = "bad_signature"


class TokenExpired(ExecutorRejection):
    code = "expired"


class ReplayDetected(ExecutorRejection):
    code = "replay"


class InvalidParams(ExecutorRejection):
    code = "invalid_params"


class ClinicalBlocked(ExecutorRejection):
    code = "clinical_blocked"


class PreconditionFailed(ExecutorRejection):
    code = "precondition_failed"


def is_send_action(action: str) -> bool:
    a = action.strip().lower()
    return (
        a in HARD_BLOCKED_ACTIONS
        or a.startswith("send")
        or "_send" in a
        or a.startswith("forward")
        or a.startswith("reply_")
    )


class MoveKanbanCardParams(BaseModel):
    model_config = ConfigDict(extra="forbid")
    proposal_id: str
    tier: Tier
    origin: Literal["approval", "override", "autonomous"]


class CreateMailDraftStubParams(BaseModel):
    model_config = ConfigDict(extra="forbid")
    proposal_id: str


class LogOverrideParams(BaseModel):
    model_config = ConfigDict(extra="forbid")
    proposal_id: str
    decision: Literal["approve", "override", "reject"]
    final_tier: Tier | None = None
    reason_code: str | None = Field(default=None, max_length=32)
    reason_text: str | None = Field(default=None, max_length=500)


class ApplyRuleDiffParams(BaseModel):
    model_config = ConfigDict(extra="forbid")
    rule_proposal_id: str
    new_sha256: str = Field(min_length=64, max_length=64)


PARAM_MODELS: dict[str, type[BaseModel]] = {
    "move_kanban_card": MoveKanbanCardParams,
    "create_mail_draft_stub": CreateMailDraftStubParams,
    "log_override": LogOverrideParams,
    "apply_rule_diff": ApplyRuleDiffParams,
}


class ExecutionResult(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: str
    proposal_id: str
    ok: bool
    detail: str


@dataclass
class Executor:
    signing_key: str
    state: StateStore
    kanban: KanbanStore
    rules: RulesStore
    decision_log: DecisionLog
    calibration: CalibrationEngine
    mail_drafts: MailDraftAdapter
    scanner: PHIScanner
    clock: Callable[[], float] = field(default=time.time)

    # ------------------------------------------------------------------ public
    def execute(self, payload: ActionToken | dict[str, Any] | str) -> ExecutionResult:
        try:
            token = self._parse(payload)
            result = self._run(token)
        except ExecutorRejection as exc:
            action = (
                payload.action
                if isinstance(payload, ActionToken)
                else str(payload.get("action", "?") if isinstance(payload, dict) else "?")
            )
            self.state.audit(action=action, outcome=exc.code)
            raise
        self.state.audit(action=result.action, proposal_id=result.proposal_id, outcome="ok")
        return result

    # ----------------------------------------------------------------- checks
    def _parse(self, payload: ActionToken | dict[str, Any] | str) -> ActionToken:
        if isinstance(payload, dict):
            action = str(payload.get("action", ""))
            if is_send_action(action):
                raise AutoSendBlocked(f"{action!r} is never executed: drafts only")
        try:
            if isinstance(payload, ActionToken):
                return payload
            if isinstance(payload, str):
                return ActionToken.model_validate_json(payload)
            return ActionToken.model_validate(payload)
        except ValidationError as exc:
            raise UnsignedPayload("payload is not a signed action token") from exc

    def _run(self, token: ActionToken) -> ExecutionResult:
        if is_send_action(token.action):
            raise AutoSendBlocked(f"{token.action!r} is never executed: drafts only")
        if token.action not in ALLOWED_ACTIONS:
            raise ActionNotAllowed(f"{token.action!r} is not an allowlisted action")
        if not token.signature:
            raise UnsignedPayload("token has no signature")
        if not verify_signature(self.signing_key, token):
            raise InvalidSignature("signature does not match")
        now = int(self.clock())
        if token.expires_at < now or token.issued_at > now + 60:
            raise TokenExpired("token expired or issued in the future")
        try:
            params = PARAM_MODELS[token.action].model_validate(token.params)
        except ValidationError as exc:
            raise InvalidParams(str(exc.errors()[0]["msg"])) from exc
        pid = getattr(params, "proposal_id", None) or getattr(params, "rule_proposal_id", None)
        if pid != token.proposal_id:
            raise InvalidParams("proposal id in params does not match the token")
        if not self.state.use_nonce(token.nonce, token.expires_at):
            raise ReplayDetected("token already used")
        handler = getattr(self, "_do_" + token.action)
        detail: str = handler(params)
        return ExecutionResult(
            action=token.action, proposal_id=token.proposal_id, ok=True, detail=detail
        )

    def _proposal(self, proposal_id: str) -> TriageProposal:
        p = self.state.get_proposal(proposal_id)
        if p is None:
            raise PreconditionFailed("unknown proposal")
        if p.ref in clinical_refs(self.state.clinical_hold_dir):
            raise ClinicalBlocked("clinical items never touch the vault or drafts")
        return p

    # ---------------------------------------------------------------- actions
    def _do_move_kanban_card(self, params: MoveKanbanCardParams) -> str:
        p = self._proposal(params.proposal_id)
        if params.origin == "autonomous":
            rule = self.rules.read().get(p.matched_rule_id or "")
            if self.calibration.mode_for_rule(rule) != "autonomous":
                raise PreconditionFailed("rule has not graduated; autonomous filing refused")
        outcome = self.kanban.update(
            lambda b: b.upsert_card(params.tier, card_text(p), p.proposal_id)
        )
        p.final_tier = params.tier
        if params.origin == "autonomous":
            p.status = "auto_filed"
        self.state.save_proposal(p)
        return f"card {outcome} in {params.tier}"

    def _do_create_mail_draft_stub(self, params: CreateMailDraftStubParams) -> str:
        p = self._proposal(params.proposal_id)
        if p.source != "mail" or not p.draft_reply:
            raise PreconditionFailed("no mail draft to stage")
        if self.scanner.scan_text(p.draft_reply):
            raise ClinicalBlocked("draft trips the PHI scanner; not staged")
        subject = p.subject if p.subject.lower().startswith("re:") else f"Re: {p.subject}"
        res = self.mail_drafts.create_draft(p.sender_address, subject, p.draft_reply, p.proposal_id)
        p.draft_staged = True
        self.state.save_proposal(p)
        return f"draft staged ({res.location.rsplit('/', 1)[-1]})"

    def _do_log_override(self, params: LogOverrideParams) -> str:
        p = self._proposal(params.proposal_id)
        if p.status not in ("pending", "auto_filed"):
            raise PreconditionFailed(f"proposal already {p.status}")
        if params.decision == "approve":
            self.calibration.record_agreement(p.matched_rule_id)
            p.status = "approved"
            p.final_tier = p.final_tier or p.tier
            self.state.save_proposal(p)
            return "approval recorded"
        if params.decision == "override" and (
            params.final_tier is None or params.final_tier == p.tier
        ):
            raise InvalidParams("an override needs a different final tier")
        domain = (
            p.sender_address.rsplit("@", 1)[1].lower()
            if p.sender_address and "@" in p.sender_address
            else None
        )
        self.decision_log.append(
            DecisionEntry(
                timestamp=utcnow(),
                proposal_id=p.proposal_id,
                item_ref=p.ref,
                source=p.source,
                sender=p.sender[:120],
                sender_domain=domain,
                subject=p.subject[:160],
                rule_id=p.matched_rule_id,
                proposed_tier=p.tier,
                final_tier=params.final_tier,
                action=params.decision,
                reason_code=params.reason_code,
                reason_text=params.reason_text,
            )
        )
        if params.decision == "override" or params.reason_code != "handled":
            self.calibration.record_override(p.matched_rule_id)
        p.status = "overridden" if params.decision == "override" else "rejected"
        p.final_tier = params.final_tier
        self.state.save_proposal(p)
        return f"{params.decision} logged"

    def _do_apply_rule_diff(self, params: ApplyRuleDiffParams) -> str:
        rp = self.state.get_rule_proposal(params.rule_proposal_id)
        if rp is None or rp.status != "pending":
            raise PreconditionFailed("unknown or already-handled rule proposal")
        if sha256_text(rp.new_text) != params.new_sha256 or rp.new_sha256 != params.new_sha256:
            raise PreconditionFailed("proposal text does not match what was approved")
        parse_rules(rp.new_text)  # must still be a valid rules file
        path = self.rules.path
        with file_lock(self.rules.lock_dir, path):
            if sha256_text(read_exact(path)) != rp.base_sha256:
                raise PreconditionFailed(
                    "priority-rules.md changed since the proposal; rerun synthesis"
                )
            atomic_write_text(path, rp.new_text)
        rp.status = "applied"
        self.state.save_rule_proposal(rp)
        return "priority-rules.md updated"


def mark_rule_proposal_rejected(state: StateStore, rule_proposal_id: str) -> bool:
    rp = state.get_rule_proposal(rule_proposal_id)
    if rp is None or rp.status != "pending":
        return False
    rp.status = "rejected"
    state.save_rule_proposal(rp)
    return True
