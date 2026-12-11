"""Deterministic non-AI executor: signatures, expiry, replay, allowlist, the
hard auto-send block, clinical registry, and zero model imports."""

from __future__ import annotations

import ast
import json
import subprocess
import sys
from pathlib import Path

import pytest

from executor.runner import (
    ALLOWED_ACTIONS,
    ActionNotAllowed,
    AutoSendBlocked,
    ClinicalBlocked,
    InvalidParams,
    InvalidSignature,
    PreconditionFailed,
    ReplayDetected,
    TokenExpired,
    UnsignedPayload,
    is_send_action,
)
from executor.tokens import ActionToken, sign_action
from kanban_core.app import App
from kanban_core.models import TriageProposal
from kanban_core.state import register_clinical_ref
from tests.conftest import SIGNING_KEY, Env

BUNDLE = Path(__file__).parents[1]


def _proposal(app: App, pid: str = "abc123def456", **kw: object) -> TriageProposal:
    fields: dict[str, object] = dict(
        proposal_id=pid,
        ref="ref" + pid[:9],
        source="mail",
        sender="Alex Example",
        sender_address="alex@example.org",
        subject="Planning",
        tier="high",
        rationale="r",
        next_step="Reply",
        draft_reply="Hi,\n\nSounds good.\n\nThanks",
        confidence=0.8,
    )
    fields.update(kw)
    p = TriageProposal.model_validate(fields)
    app.state.save_proposal(p)
    return p


def _move(pid: str, key: str = SIGNING_KEY, **kw: object) -> ActionToken:
    return sign_action(
        key, "move_kanban_card", {"proposal_id": pid, "tier": "high", "origin": "approval"}, pid,
        **kw,  # type: ignore[arg-type]
    )  # fmt: skip


def test_valid_token_runs(env: Env) -> None:
    app = env.app()
    p = _proposal(app)
    res = app.executor.execute(_move(p.proposal_id))
    assert res.ok and "added" in res.detail
    assert app.kanban.read().find_card(p.proposal_id) is not None


@pytest.mark.parametrize(
    "action",
    ["send_email", "send_message", "SEND_EMAIL", "send_whatsapp", "forward_email", "reply_all",
     "send", "sendNow", "mail_send_now", "post_message"],
)  # fmt: skip
def test_send_actions_blocked_even_when_validly_signed(env: Env, action: str) -> None:
    app = env.app()
    p = _proposal(app)
    token = sign_action(SIGNING_KEY, action, {"proposal_id": p.proposal_id}, p.proposal_id)
    with pytest.raises(AutoSendBlocked):
        app.executor.execute(token)
    # ...and as a raw dict / JSON string, before any parsing happens.
    with pytest.raises(AutoSendBlocked):
        app.executor.execute({"action": action})
    with pytest.raises(AutoSendBlocked):
        app.executor.execute(token.model_dump_json())
    assert is_send_action(action)


def test_allowlist_has_no_send_action() -> None:
    assert not any(is_send_action(a) for a in ALLOWED_ACTIONS)
    assert {
        "move_kanban_card",
        "create_mail_draft_stub",
        "log_override",
        "apply_rule_diff",
    } == ALLOWED_ACTIONS


def test_unknown_action_rejected(env: Env) -> None:
    app = env.app()
    token = sign_action(SIGNING_KEY, "delete_vault", {}, "x")
    with pytest.raises(ActionNotAllowed):
        app.executor.execute(token)


def test_unsigned_and_malformed_payloads_rejected(env: Env) -> None:
    app = env.app()
    p = _proposal(app)
    good = _move(p.proposal_id)
    unsigned = good.model_copy(update={"signature": ""})
    with pytest.raises(UnsignedPayload):
        app.executor.execute(unsigned)
    with pytest.raises(UnsignedPayload):
        app.executor.execute({"action": "move_kanban_card", "params": {}})
    with pytest.raises(UnsignedPayload):
        app.executor.execute("not json at all")
    assert app.kanban.read().find_card(p.proposal_id) is None


def test_tampered_or_foreign_signatures_rejected(env: Env) -> None:
    app = env.app()
    p = _proposal(app)
    good = _move(p.proposal_id)
    tampered = good.model_copy(
        update={"params": {**good.params, "tier": "urgent"}}
    )  # params changed after signing
    with pytest.raises(InvalidSignature):
        app.executor.execute(tampered)
    foreign = _move(p.proposal_id, key="another-key-of-sufficient-length-0000000000")
    with pytest.raises(InvalidSignature):
        app.executor.execute(foreign)
    with pytest.raises(ValueError):
        sign_action("short", "move_kanban_card", {}, "x")  # weak keys refused


def test_expired_and_future_tokens_rejected(env: Env) -> None:
    app = env.app()
    p = _proposal(app)
    with pytest.raises(TokenExpired):
        app.executor.execute(_move(p.proposal_id, ttl_s=60, now=1_000))
    future = _move(p.proposal_id, now=int(app.executor.clock()) + 3600)
    with pytest.raises(TokenExpired):
        app.executor.execute(future)


def test_replay_rejected(env: Env) -> None:
    app = env.app()
    p = _proposal(app)
    token = _move(p.proposal_id)
    app.executor.execute(token)
    with pytest.raises(ReplayDetected):
        app.executor.execute(token)


def test_params_must_be_typed_and_match(env: Env) -> None:
    app = env.app()
    p = _proposal(app)
    extra = sign_action(
        SIGNING_KEY,
        "move_kanban_card",
        {"proposal_id": p.proposal_id, "tier": "high", "origin": "approval", "to": "x@y.z"},
        p.proposal_id,
    )
    with pytest.raises(InvalidParams):
        app.executor.execute(extra)
    mismatch = sign_action(
        SIGNING_KEY,
        "move_kanban_card",
        {"proposal_id": "other1234567", "tier": "high", "origin": "approval"},
        p.proposal_id,
    )
    with pytest.raises(InvalidParams):
        app.executor.execute(mismatch)
    bad_tier = sign_action(
        SIGNING_KEY,
        "move_kanban_card",
        {"proposal_id": p.proposal_id, "tier": "critical", "origin": "approval"},
        p.proposal_id,
    )
    with pytest.raises(InvalidParams):
        app.executor.execute(bad_tier)


def test_clinical_refs_are_blocked_from_every_action(env: Env) -> None:
    app = env.app()
    p = _proposal(app)
    register_clinical_ref(app.state.clinical_hold_dir, p.ref)
    with pytest.raises(ClinicalBlocked):
        app.executor.execute(_move(p.proposal_id))
    draft = sign_action(
        SIGNING_KEY, "create_mail_draft_stub", {"proposal_id": p.proposal_id}, p.proposal_id
    )
    with pytest.raises(ClinicalBlocked):
        app.executor.execute(draft)
    assert app.kanban.read().find_card(p.proposal_id) is None
    assert not any(app.state.drafts_dir.glob("*"))


def test_draft_stub_is_unsent_and_phi_checked(env: Env) -> None:
    app = env.app()
    p = _proposal(app)
    t = sign_action(
        SIGNING_KEY, "create_mail_draft_stub", {"proposal_id": p.proposal_id}, p.proposal_id
    )
    app.executor.execute(t)
    eml = (app.state.drafts_dir / f"{p.proposal_id}.eml").read_text()
    assert "X-Unsent: 1" in eml and "Subject: Re: Planning" in eml
    risky = _proposal(app, "fff000111222", draft_reply="Attached are the session notes.")
    t = sign_action(
        SIGNING_KEY, "create_mail_draft_stub", {"proposal_id": risky.proposal_id}, risky.proposal_id
    )
    with pytest.raises(ClinicalBlocked):
        app.executor.execute(t)


def test_unknown_proposal_and_double_decisions(env: Env) -> None:
    app = env.app()
    with pytest.raises(PreconditionFailed):
        app.executor.execute(_move("nosuch000000"))
    p = _proposal(app)
    approve = {"proposal_id": p.proposal_id, "decision": "approve"}
    app.executor.execute(sign_action(SIGNING_KEY, "log_override", approve, p.proposal_id))
    with pytest.raises(PreconditionFailed):
        app.executor.execute(sign_action(SIGNING_KEY, "log_override", approve, p.proposal_id))


def test_audit_log_is_metadata_only(env: Env) -> None:
    app = env.app()
    p = _proposal(app)
    app.executor.execute(_move(p.proposal_id))
    with pytest.raises(AutoSendBlocked):
        app.executor.execute({"action": "send_email", "params": {"body": "BODYTEXT"}})
    lines = (app.state.root / "executor-audit.jsonl").read_text().splitlines()
    records = [json.loads(x) for x in lines]
    assert [r["outcome"] for r in records] == ["ok", "auto_send_blocked"]
    assert "BODYTEXT" not in "\n".join(lines)


def _imports(path: Path) -> set[str]:
    mods: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            mods.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            mods.add(node.module)
    return mods


FORBIDDEN_IN_EXECUTOR = ("agents", "kanban_core.llm", "kanban_core.router", "kanban_core.prompts")


def test_executor_source_imports_no_model_code() -> None:
    for path in (BUNDLE / "executor").glob("*.py"):
        for mod in _imports(path):
            assert not mod.startswith(FORBIDDEN_IN_EXECUTOR), f"{path.name} imports {mod}"
            assert mod.split(".")[0] not in {"anthropic", "openai", "httpx", "requests"}


def test_executor_transitively_loads_no_model_code() -> None:
    code = (
        "import sys, executor.runner, executor.tokens, executor.macuse_adapters\n"
        "bad = [m for m in sys.modules if m.startswith(('agents', 'kanban_core.llm', "
        "'kanban_core.router', 'kanban_core.prompts', 'telegram_bot'))]\n"
        "print(','.join(bad))\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], cwd=BUNDLE, capture_output=True, text=True, check=True
    )
    assert out.stdout.strip() == ""


def test_draft_adapters_have_no_send_capability() -> None:
    from executor import macuse_adapters as m

    for name in dir(m):
        obj = getattr(m, name)
        if isinstance(obj, type):
            assert not [a for a in dir(obj) if is_send_action(a)], name
    with pytest.raises(m.AdapterNotConfigured):
        m.MacuseMailDraftAdapter("/usr/bin/true", "mail send --to {to}", Path("/tmp"))
