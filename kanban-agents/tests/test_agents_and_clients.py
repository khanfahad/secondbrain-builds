"""Agents (research memory, comms), role policies, versioned prompts, and the model
clients, including a real HTTP round trip to a fake Ollama on loopback."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, ClassVar

import pytest

from agents.kanban_comms import KanbanComms
from agents.research_memory import ResearchMemory, load_zotero_docs
from kanban_core.config import PROMPTS_DIR
from kanban_core.llm import (
    AnthropicClient,
    GeminiClient,
    LLMError,
    OllamaClient,
    extract_json_object,
    urllib_transport,
)
from kanban_core.models import ClearedItem
from kanban_core.phi import PHIScanner
from kanban_core.prompts import PromptError, load_prompt, parse_prompt
from kanban_core.roles import POLICIES, PermissionDenied, require_backend, require_tool
from kanban_core.router import EscalationRouter
from obsidian.rules import parse_rules
from obsidian.vault import VaultLayout
from tests.conftest import Env, FakeLLM, SpyCloud, make_item

PROMPT_ROLES = {
    "gatekeeper": "gatekeeper",
    "clinical_airgap": "clinical_airgap",
    "kanban_comms": "kanban_comms",
    "research_memory": "research_memory",
    "synthesize_rules": "rule_synthesizer",
}


def cleared(**kw: Any) -> ClearedItem:
    it = make_item("c1", **kw)
    return ClearedItem(
        ref=it.ref,
        item_id=it.item_id,
        source=it.source,
        sender=it.sender,
        sender_address=it.sender_address,
        subject=it.subject,
        body=it.body,
        received_at=it.received_at,
    )


# ----------------------------------------------------------------- prompts/roles
@pytest.mark.parametrize("name", sorted(PROMPT_ROLES))
def test_prompts_are_versioned_and_match_role_policy(name: str) -> None:
    p = load_prompt(name)
    assert p.version.count(".") == 2
    assert p.role == PROMPT_ROLES[name]
    policy = POLICIES[p.role]  # type: ignore[index]
    assert set(p.allowed_backends) == set(policy.backends)
    system, user = p.render(
        **{v: "X" for v in p.variables}  # every placeholder filled
    )
    assert "{{" not in system + user


def test_only_comms_may_ever_use_the_cloud() -> None:
    assert [r for r, pol in POLICIES.items() if "cloud" in pol.backends] == ["kanban_comms"]
    with pytest.raises(PermissionDenied):
        require_backend("gatekeeper", "cloud")
    with pytest.raises(PermissionDenied):
        require_tool("kanban_comms", "write_clinical_hold")
    with pytest.raises(PermissionDenied):
        require_tool("research_memory", "read_inbox_item")


def test_prompt_parser_rejects_bad_files() -> None:
    with pytest.raises(PromptError):
        parse_prompt("x", "no frontmatter")
    with pytest.raises(PromptError):
        parse_prompt("x", "---\nid: x\nversion: 1.0.0\nrole: gatekeeper\n---\n## System\nhi\n")
    assert (PROMPTS_DIR / "CHANGELOG.md").exists()


# --------------------------------------------------------------- research memory
def test_research_links_notes_and_zotero_read_only(env: Env) -> None:
    v = env.vault
    (v / "Projects").mkdir()
    (v / "Projects" / "Grant renewal 2026.md").write_text(
        "Grant renewal timeline, budget narrative and reviewer feedback."
    )
    (v / "Projects" / "Garden.md").write_text("Tomatoes and basil.")
    (v / "People" / "Someone.md").write_text("grant grant grant renewal")  # People/ is fine
    (v / "System" / "secret-ish.md").write_text("grant renewal")  # System/ excluded
    bib = env.root / "lib.bib"
    bib.write_text(
        "@article{smith2024grants,\n  title = {Writing grant renewals that work},\n"
        "  year = {2024},\n}\n@book{doe2020,\n  title = {Gardening},\n}\n"
    )
    csl = env.root / "lib.json"
    csl.write_text(json.dumps([{"id": "lee2023", "title": "Budget narratives for renewals"}]))
    before = (bib.read_bytes(), csl.read_bytes())

    rm = ResearchMemory(v, (bib, csl), reranker=FakeLLM())
    links = rm.link(cleared(subject="Grant renewal budget", body="Need the renewal budget."))
    assert "Grant renewal 2026" in links.notes
    assert "Garden" not in links.notes and "secret-ish" not in links.notes
    assert {"smith2024grants", "lee2023"} & set(links.citations)
    assert "[[Grant renewal 2026]]" in links.as_wikilinks()
    assert (bib.read_bytes(), csl.read_bytes()) == before
    assert {d.key for d in load_zotero_docs((bib, csl))} == {
        "smith2024grants",
        "doe2020",
        "lee2023",
    }


def test_research_refuses_uncleared_items_and_cloud_rerankers(env: Env) -> None:
    rm = ResearchMemory(env.vault)
    with pytest.raises(PermissionError):
        rm.link(make_item("x"))  # type: ignore[arg-type]
    (env.vault / "Note.md").write_text("meeting next week planning")
    with pytest.raises(PermissionError):
        ResearchMemory(env.vault, reranker=SpyCloud()).link(cleared())


# ----------------------------------------------------------------------- comms
def test_comms_tier_comes_from_rule_then_person_then_model(env: Env) -> None:
    layout = VaultLayout(env.vault)
    spec = parse_rules(layout.priority_rules.read_text())
    local = FakeLLM()
    comms = KanbanComms(EscalationRouter(local, None, False, PHIScanner()), layout, PHIScanner())

    p = comms.triage(cleared(subject="Final reminder: form due today"), spec)
    assert (p.tier, p.matched_rule_id, p.llm_tier or "moderate") == (
        "urgent",
        "deadline-today",
        "moderate",
    )
    (layout.people / "Board Chair.md").write_text(
        "---\nemails: [chair@board.example]\ndefault_tier: high\n---\n"
    )
    comms2 = KanbanComms(EscalationRouter(local, None, False, PHIScanner()), layout, PHIScanner())
    p = comms2.triage(cleared(address="chair@board.example"), spec)
    assert p.tier == "high" and p.matched_rule_id is None
    p = comms2.triage(cleared(), spec)
    assert p.tier == "moderate"  # the model's answer


def test_comms_uses_voice_profile_and_drops_risky_drafts(env: Env) -> None:
    layout = VaultLayout(env.vault)
    layout.voice_profile.write_text("VOICE-MARKER: brief and warm")
    spec = parse_rules(layout.priority_rules.read_text())
    local = FakeLLM()
    comms = KanbanComms(EscalationRouter(local, None, False, PHIScanner()), layout, PHIScanner())
    p = comms.triage(cleared(), spec)
    assert "VOICE-MARKER" in local.calls[-1].system
    assert p.draft_reply
    local.responses["TriageLLMOutput"] = {**_triage_out(), "draft_reply": "See the session notes."}
    assert comms.triage(cleared(), spec).draft_reply is None
    # Calendar items never get reply drafts.
    local.responses["TriageLLMOutput"] = _triage_out()
    assert comms.triage(cleared(source="calendar"), spec).draft_reply is None


def _triage_out() -> dict[str, Any]:
    return {
        "tier": "low",
        "rationale": "r",
        "next_step": "n",
        "draft_reply": "Hi, thanks.",
        "confidence": 0.5,
    }


def test_complex_cleared_items_escalate_to_cloud_end_to_end(env: Env) -> None:
    env.local.responses["GatekeeperLLMOutput"] = {
        "phi_risk": False,
        "risk_categories": [],
        "complexity": "cloud_escalate",
    }
    env.cloud.responses["TriageLLMOutput"] = {**_triage_out(), "tier": "high"}
    env.drop(make_item("big", subject="Strategy memo", body="Synthesize these five options."))
    app = env.app()
    app.pipeline().run_once()
    (p,) = app.state.pending_proposals()
    assert p.backend == "cloud" and p.tier == "high"
    assert len(env.cloud.calls) == 1
    assert app.router.stats.cloud_calls == 1
    # The gatekeeper itself never runs on the cloud.
    assert env.cloud.roles() == ["TriageLLMOutput"]


def test_cloud_off_by_default(env: Env) -> None:
    env.local.responses["GatekeeperLLMOutput"] = {"phi_risk": False, "complexity": "cloud_escalate"}
    env.drop(make_item("big"))
    app = env.app(allow_cloud_escalation=False)
    app.pipeline().run_once()
    assert env.cloud.calls == []


# --------------------------------------------------------------------- clients
class _FakeOllama(BaseHTTPRequestHandler):
    seen: ClassVar[list[tuple[str, str, dict[str, Any]]]] = []

    def _reply(self, obj: dict[str, Any]) -> None:
        body = json.dumps(obj).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        type(self).seen.append(("GET", self.path, {}))
        if self.path == "/api/tags":
            self._reply({"models": [{"name": "local-test-model"}]})
        else:
            self.send_error(404)

    def do_POST(self) -> None:
        n = int(self.headers.get("Content-Length", "0"))
        payload = json.loads(self.rfile.read(n))
        type(self).seen.append(("POST", self.path, payload))
        if self.path == "/api/chat":
            content = '```json\n{"phi_risk": false, "complexity": "local"}\n```'
            self._reply({"message": {"role": "assistant", "content": content}})
        elif self.path == "/api/embed":
            self._reply({"embeddings": [[1.0, 0.0] for _ in payload["input"]]})
        else:
            self.send_error(405)

    def log_message(self, *args: Any) -> None:
        pass


@pytest.fixture
def ollama_server() -> Iterator[str]:
    _FakeOllama.seen = []
    srv = HTTPServer(("127.0.0.1", 0), _FakeOllama)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


def test_ollama_client_over_real_http(ollama_server: str) -> None:
    c = OllamaClient(ollama_server, "local-test-model", embed_model="embed-test")
    assert c.is_loopback and c.kind == "local"
    assert c.list_models() == ["local-test-model"]
    out = c.generate_json("sys", "user", {"title": "GatekeeperLLMOutput"})
    assert out == {"phi_risk": False, "complexity": "local"}
    assert c.embed(["a", "b"]) == [[1.0, 0.0], [1.0, 0.0]]
    methods = [(m, p) for m, p, _ in _FakeOllama.seen]
    assert methods == [("GET", "/api/tags"), ("POST", "/api/chat"), ("POST", "/api/embed")]
    chat = _FakeOllama.seen[1][2]
    assert chat["format"] == {"title": "GatekeeperLLMOutput"} and chat["stream"] is False


def test_ollama_errors_and_url_checks(ollama_server: str) -> None:
    with pytest.raises(LLMError):
        OllamaClient("file:///etc/passwd", "m")
    with pytest.raises(LLMError):
        OllamaClient(ollama_server, "").generate_json("s", "p", {})
    with pytest.raises(LLMError):
        urllib_transport("http://127.0.0.1:9/never", {}, {}, 0.5)  # closed port
    assert not OllamaClient("http://192.0.2.5:11434", "m").is_loopback


def test_cloud_clients_send_keys_only_in_headers() -> None:
    sent: list[tuple[str, dict[str, Any], dict[str, str]]] = []

    def transport(
        url: str, payload: dict[str, Any] | None, headers: dict[str, str], timeout: float
    ) -> dict[str, Any]:
        sent.append((url, payload or {}, headers))
        if "anthropic" in url:
            return {"content": [{"type": "text", "text": '{"ok": true}'}]}
        return {"candidates": [{"content": {"parts": [{"text": '{"ok": true}'}]}}]}

    a = AnthropicClient("test-key-A", "m1", transport=transport)
    g = GeminiClient("test-key-G", "m2", transport=transport)
    assert a.kind == g.kind == "cloud"
    assert a.generate_json("s", "p", {}) == {"ok": True}
    assert g.generate_json("s", "p", {}) == {"ok": True}
    for url, payload, _headers in sent:
        assert "test-key" not in url and "test-key" not in json.dumps(payload)
    assert sent[0][2]["x-api-key"] == "test-key-A"
    assert sent[1][2]["x-goog-api-key"] == "test-key-G"
    with pytest.raises(LLMError):
        AnthropicClient("", "m")


def test_extract_json_object() -> None:
    assert extract_json_object('Sure! {"a": 1} done') == {"a": 1}
    with pytest.raises(LLMError):
        extract_json_object("[1, 2]")
    with pytest.raises(LLMError):
        extract_json_object("no json")


def test_prompt_files_live_outside_python() -> None:
    names = {p.stem for p in Path(PROMPTS_DIR).glob("*.md")} - {"CHANGELOG"}
    assert names == set(PROMPT_ROLES)
