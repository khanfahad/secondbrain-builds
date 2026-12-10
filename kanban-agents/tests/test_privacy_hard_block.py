"""Clinical / PHI hard block, end to end.

Proves that for a clinical item, zero bytes of its content reach the cloud router,
any file in the Obsidian vault, or any Telegram request, whichever way it was
detected (keyword, sender domain, tag, or the local model alone).
"""

from __future__ import annotations

import json
import os
import socket
import stat
from pathlib import Path

import pytest

from agents.clinical_airgap import AirgapViolation, ClinicalAirgap
from agents.gatekeeper import Gatekeeper
from agents.schemas import GatekeeperVerdict
from kanban_core.egress import EgressBlocked, egress_guard_active, no_egress
from kanban_core.llm import OllamaClient
from kanban_core.models import ClearedItem
from kanban_core.phi import PHIScanner
from kanban_core.router import EscalationRouter, RouterRefused
from tests.conftest import CANARY, Env, FakeLLM, SpyCloud, clinical_item, make_item

pytestmark = pytest.mark.e2e


def _assert_no_canary(env: Env) -> None:
    assert CANARY not in env.cloud.all_bytes(), "clinical content reached the cloud router"
    assert CANARY not in env.vault_bytes(), "clinical content reached the Obsidian vault"
    assert CANARY not in env.telegram.all_bytes(), "clinical content reached Telegram"
    assert all(CANARY not in u for u in env.telegram.urls)


def test_keyword_clinical_item_never_leaves_the_hold(env: Env) -> None:
    item = clinical_item()
    env.drop(item)
    app = env.app()
    summary = app.pipeline().run_once()

    assert summary.clinical_held == 1
    assert summary.proposed == 0
    assert env.cloud.calls == []  # zero cloud calls of any kind
    _assert_no_canary(env)
    # Gatekeeper did not even need the model: deterministic hit.
    assert "GatekeeperLLMOutput" not in env.local.roles()
    # Telegram got exactly one metadata-only notice: the ref, nothing else.
    texts = env.telegram.texts()
    assert len(texts) == 1 and item.ref in texts[0]
    assert "reply_markup" not in env.telegram.sent()[0]  # no buttons for clinical items
    # The hold record exists locally with owner-only permissions, outside the vault.
    rec = app.state.clinical_hold_dir / f"{item.ref}.json"
    assert rec.exists()
    assert stat.S_IMODE(rec.stat().st_mode) == 0o600
    assert stat.S_IMODE(app.state.clinical_hold_dir.stat().st_mode) == 0o700
    assert not str(rec).startswith(str(env.vault))
    # The raw inbox file was moved into the private hold, not left in the inbox.
    assert not list(env.inbox.glob("*.json"))
    raw = app.state.clinical_hold_dir / "raw" / f"{item.ref}.json"
    assert stat.S_IMODE(raw.stat().st_mode) == 0o600
    # The kanban board was not touched at all.
    assert app.kanban.read().find_card(item.ref) is None


def test_sender_domain_and_tag_detection(env: Env) -> None:
    by_domain = make_item(
        "d1", subject=f"Quick question {CANARY}", body=CANARY, address="ops@clinic.example"
    )
    by_tag = make_item("t1", subject=f"Note {CANARY}", body=CANARY, tags=("phi",))
    env.drop(by_domain, by_tag)
    summary = env.app().pipeline().run_once()
    assert summary.clinical_held == 2
    _assert_no_canary(env)


def test_model_only_detection_is_still_blocked(env: Env) -> None:
    # Nothing a keyword would catch; only the local model flags it.
    env.local.responses["GatekeeperLLMOutput"] = {
        "phi_risk": True,
        "risk_categories": ["identifiable person + care context"],
        "complexity": "cloud_escalate",
    }
    item = make_item("m1", subject=f"Follow-up for {CANARY}", body=f"About {CANARY} last week.")
    env.drop(item)
    summary = env.app().pipeline().run_once()
    assert summary.clinical_held == 1
    assert env.cloud.calls == []
    _assert_no_canary(env)


def test_model_cannot_unflag_a_deterministic_hit(env: Env) -> None:
    gk = Gatekeeper(FakeLLM(responses={"GatekeeperLLMOutput": {"phi_risk": False}}), PHIScanner())
    v = gk.assess(clinical_item())
    assert v.clinical and not v.llm_used


def test_gatekeeper_down_defers_instead_of_guessing(env: Env) -> None:
    env.local.fail.add("GatekeeperLLMOutput")
    env.drop(make_item("x1"))
    summary = env.app().pipeline().run_once()
    assert summary.deferred == 1 and summary.proposed == 0
    assert env.cloud.calls == [] and env.telegram.requests == []
    assert list(env.inbox.glob("*.json")), "deferred item stays in the inbox for the next run"


def test_clinical_items_cannot_be_cleared_or_routed() -> None:
    item = clinical_item()
    verdict = GatekeeperVerdict(
        ref=item.ref, clinical=True, reasons=("kw",), complexity="local", llm_used=False
    )
    with pytest.raises(PermissionError):
        Gatekeeper.clear(item, verdict)
    router = EscalationRouter(FakeLLM(), SpyCloud(), True, PHIScanner())
    with pytest.raises(RouterRefused):
        router.generate_json("kanban_comms", item, "s", "p", {})  # type: ignore[arg-type]


def _cleared(body: str, complexity: str = "cloud_escalate") -> ClearedItem:
    it = make_item("c1", body=body)
    return ClearedItem(
        ref=it.ref,
        item_id=it.item_id,
        source=it.source,
        sender=it.sender,
        sender_address=it.sender_address,
        subject=it.subject,
        body=it.body,
        received_at=it.received_at,
        complexity=complexity,
    )


def test_router_only_escalates_when_every_gate_is_open() -> None:
    local, cloud = FakeLLM(), SpyCloud()
    schema = {"title": "TriageLLMOutput"}
    item = _cleared("A long strategy memo to synthesize.")

    r = EscalationRouter(local, cloud, True, PHIScanner())
    assert r.generate_json("kanban_comms", item, "sys", "prompt", schema)[1] == "cloud"
    # Escalation switched off -> local.
    r = EscalationRouter(local, cloud, False, PHIScanner())
    assert r.generate_json("kanban_comms", item, "sys", "prompt", schema)[1] == "local"
    # Role not allowed to use cloud -> local.
    r = EscalationRouter(local, cloud, True, PHIScanner())
    assert r.generate_json("gatekeeper", item, "s", "p", {"title": "GatekeeperLLMOutput"})[1] == (
        "local"
    )
    # Not marked complex -> local.
    assert r.generate_json("kanban_comms", _cleared("x", "local"), "s", "p", schema)[1] == "local"
    # Final prompt trips the PHI scanner -> silently local, counted as blocked.
    before = len(cloud.calls)
    out = r.generate_json(
        "kanban_comms", item, "sys", f"see the session notes for {CANARY}", schema
    )
    assert out[1] == "local"
    assert len(cloud.calls) == before and r.stats.cloud_blocked == 1
    assert CANARY not in cloud.all_bytes()


def test_router_refuses_a_cloud_model_in_the_local_slot() -> None:
    with pytest.raises(RouterRefused):
        EscalationRouter(SpyCloud(), None, False, PHIScanner())


def test_airgap_refuses_when_egress_is_possible(tmp_path: Path) -> None:
    item = clinical_item()
    v = GatekeeperVerdict(
        ref=item.ref, clinical=True, reasons=("kw",), complexity="local", llm_used=False
    )
    with pytest.raises(AirgapViolation):
        ClinicalAirgap(tmp_path, cloud_clients=[SpyCloud()]).hold(item, v)
    with pytest.raises(AirgapViolation):
        ClinicalAirgap(tmp_path, enabled_egress_flags=["CLINICAL_ALLOW_NETWORK"]).hold(item, v)
    with pytest.raises(AirgapViolation):
        ClinicalAirgap(tmp_path, llm=SpyCloud()).hold(item, v)
    remote = OllamaClient("http://10.1.2.3:11434", "m")
    with pytest.raises(AirgapViolation):
        ClinicalAirgap(tmp_path, llm=remote).hold(item, v)
    assert not any(tmp_path.iterdir()), "nothing written when preflight fails"


def test_egress_flag_in_env_disables_the_clinical_path(env: Env) -> None:
    env.drop(clinical_item())
    app = env.app(clinical_egress_flags=("CLINICAL_ALLOW_CLOUD",))
    with pytest.raises(AirgapViolation):
        app.pipeline().run_once()
    _assert_no_canary(env)


def test_no_egress_blocks_non_loopback_sockets() -> None:
    assert not egress_guard_active()
    with no_egress():
        assert egress_guard_active()
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            with pytest.raises(EgressBlocked):
                s.connect(("192.0.2.1", 443))  # TEST-NET-1, never routable
            with pytest.raises(EgressBlocked):
                s.connect_ex(("198.51.100.7", 80))
        finally:
            s.close()
        with pytest.raises(EgressBlocked):
            socket.create_connection(("api.example.com", 443), timeout=0.1)
        # Loopback stays allowed (that's where Ollama lives).
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        c = socket.create_connection(srv.getsockname(), timeout=1)
        c.close()
        srv.close()
    assert not egress_guard_active()
    assert socket.socket.connect.__name__ == "connect"


def test_hold_records_contain_only_codes_not_content(env: Env) -> None:
    env.drop(clinical_item())
    app = env.app()
    app.pipeline().run_once()
    hold = app.state.clinical_hold_dir
    data = json.loads((hold / f"{clinical_item().ref}.json").read_text())
    assert CANARY not in json.dumps(data["reasons"])
    assert os.stat(hold).st_mode & 0o077 == 0
