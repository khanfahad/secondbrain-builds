"""Shared fakes and fixtures. All data here is synthetic; no real people or records.

* ``FakeLLM``      a local model scripted per role (matched by output-schema title)
* ``SpyCloud``     a "cloud" model that records every byte it is sent
* ``FakeTelegram`` a Telegram transport that records every request and serves updates
* ``env``          a complete, isolated environment: temp vault (from the bundled
                   templates), temp state dir, Settings and a wired ``App``
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

import pytest

from kanban_core.app import App, Overrides, build_app
from kanban_core.config import Settings
from kanban_core.intake import JsonDropSource
from kanban_core.llm import LLMError
from kanban_core.models import InboxItem
from obsidian.vault import VaultLayout, init_vault

SIGNING_KEY = "test-only-signing-key-" + "0" * 42  # synthetic, >= 32 chars
WORK_TOKEN = "1000000001:TEST_work_bot_token_synthetic_xxxxxxxx"
FAMILY_TOKEN = "1000000002:TEST_family_bot_token_synthetic_xxxxxx"
OWNER_ID = 424242
STRANGER_ID = 999001

# A synthetic marker planted in clinical test items. It must never appear in any
# byte that leaves the clinical hold: cloud calls, vault files or Telegram requests.
CANARY = "ZQXCANARY7731"

Responder = dict[str, Any] | Callable[[str, str], dict[str, Any]]

DEFAULT_RESPONSES: dict[str, dict[str, Any]] = {
    "GatekeeperLLMOutput": {"phi_risk": False, "risk_categories": [], "complexity": "local"},
    "AirgapLLMOutput": {"tier": "high", "next_step": "Handle in the local clinical system."},
    "TriageLLMOutput": {
        "tier": "moderate",
        "rationale": "Routine request with no deadline.",
        "next_step": "Reply with the requested times.",
        "draft_reply": "Hi,\n\nThursday afternoon works for me.\n\nThanks",
        "confidence": 0.7,
    },
    "ResearchRerankOutput": {"notes": [], "citations": []},
    "SynthesisSummaryOutput": {"summary": "Proposed rule changes from recent overrides."},
}


@dataclass
class LLMCall:
    role: str
    system: str
    prompt: str


@dataclass
class FakeLLM:
    """Scripted local model. ``responses`` maps a schema title to a dict or callable."""

    name: str = "fake-local"
    kind: Literal["local", "cloud"] = "local"
    responses: dict[str, Responder] = field(default_factory=dict)
    fail: set[str] = field(default_factory=set)
    calls: list[LLMCall] = field(default_factory=list)

    def generate_json(self, system: str, prompt: str, schema: dict[str, Any]) -> dict[str, Any]:
        title = str(schema.get("title", "?"))
        self.calls.append(LLMCall(title, system, prompt))
        if title in self.fail:
            raise LLMError("scripted failure")
        resp = self.responses.get(title, DEFAULT_RESPONSES.get(title))
        if resp is None:
            raise LLMError(f"no scripted response for {title}")
        return resp(system, prompt) if callable(resp) else dict(resp)

    def roles(self) -> list[str]:
        return [c.role for c in self.calls]


@dataclass
class SpyCloud(FakeLLM):
    name: str = "spy-cloud"
    kind: Literal["local", "cloud"] = "cloud"

    def all_bytes(self) -> str:
        return "\n".join(c.system + "\n" + c.prompt for c in self.calls)


@dataclass
class FakeTelegram:
    """Records every request; serves queued getUpdates batches."""

    requests: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    update_batches: list[list[dict[str, Any]]] = field(default_factory=list)
    urls: list[str] = field(default_factory=list)

    def __call__(self, url: str, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
        method = url.rsplit("/", 1)[-1]
        self.urls.append(url)
        self.requests.append((method, json.loads(json.dumps(payload))))
        if method == "getUpdates":
            return {"ok": True, "result": self.update_batches.pop(0) if self.update_batches else []}
        return {"ok": True, "result": {"message_id": len(self.requests)}}

    def sent(self, method: str = "sendMessage") -> list[dict[str, Any]]:
        return [p for m, p in self.requests if m == method]

    def texts(self) -> list[str]:
        return [str(p.get("text", "")) for p in self.sent()]

    def last_keyboard(self) -> list[list[dict[str, str]]]:
        for p in reversed(self.sent()):
            if "reply_markup" in p:
                kb: list[list[dict[str, str]]] = p["reply_markup"]["inline_keyboard"]
                return kb
        raise AssertionError("no keyboard was sent")

    def all_bytes(self) -> str:
        return json.dumps(self.requests, ensure_ascii=False)


def make_item(
    item_id: str,
    *,
    subject: str = "Meeting next week",
    body: str = "Could we find a time to meet next week?",
    sender: str = "Alex Example",
    address: str | None = "alex@example.org",
    source: str = "mail",
    tags: tuple[str, ...] = (),
) -> InboxItem:
    return InboxItem(
        item_id=item_id,
        source=source,
        sender=sender,
        sender_address=address,
        subject=subject,
        body=body,
        received_at=datetime(2026, 1, 5, 9, 0, tzinfo=UTC),
        tags=tags,
    )


def clinical_item(item_id: str = "clin-1") -> InboxItem:
    """Synthetic clinical item: nothing in it describes a real person."""
    return make_item(
        item_id,
        subject=f"Session notes for {CANARY}",
        body=f"Progress note: {CANARY} attended the therapy session. DOB 01/02/1990.",
        sender=f"Front Desk {CANARY}",
        address="desk@clinic.example",
    )


@dataclass
class Env:
    root: Path
    vault: Path
    state_dir: Path
    inbox: Path
    layout: VaultLayout
    local: FakeLLM
    cloud: SpyCloud
    telegram: FakeTelegram
    settings_kwargs: dict[str, Any]

    def settings(self, **overrides: Any) -> Settings:
        return Settings(**{**self.settings_kwargs, **overrides})

    def app(self, **overrides: Any) -> App:
        s = self.settings(**overrides)
        source = JsonDropSource(self.inbox, s.state_dir / "clinical-hold")
        return build_app(
            s,
            Overrides(
                local_llm=self.local,
                cloud_llm=self.cloud,
                telegram_transport=self.telegram,
                source=source,
            ),
        )

    def drop(self, *items: InboxItem) -> None:
        self.inbox.mkdir(parents=True, exist_ok=True)
        for it in items:
            (self.inbox / f"{it.item_id}.json").write_text(it.model_dump_json(), encoding="utf-8")

    def vault_bytes(self) -> str:
        return "\n".join(
            p.read_text(encoding="utf-8", errors="replace")
            for p in sorted(self.vault.rglob("*"))
            if p.is_file()
        )


@pytest.fixture
def env(tmp_path: Path) -> Env:
    vault = tmp_path / "vault"
    vault.mkdir()
    layout = VaultLayout(vault)
    init_vault(layout)
    state = tmp_path / "state"
    kwargs: dict[str, Any] = {
        "vault_path": vault,
        "state_dir": state,
        "inbox_dir": tmp_path / "inbox",
        "v1_config_dir": tmp_path / "v1",
        "ollama_model": "local-test-model",
        "cloud_provider": "anthropic",
        "cloud_model": "cloud-test-model",
        "anthropic_api_key": "test-only-not-a-key",
        "allow_cloud_escalation": True,
        "telegram_work_bot_token": WORK_TOKEN,
        "telegram_family_bot_token": FAMILY_TOKEN,
        "telegram_allowed_user_id": OWNER_ID,
        "action_signing_key": SIGNING_KEY,
        "clinical_sender_domains": ("clinic.example",),
    }
    return Env(
        root=tmp_path,
        vault=vault,
        state_dir=state,
        inbox=tmp_path / "inbox",
        layout=layout,
        local=FakeLLM(),
        cloud=SpyCloud(),
        telegram=FakeTelegram(),
        settings_kwargs=kwargs,
    )


def press(data: str, user_id: int = OWNER_ID, update_id: int = 1) -> dict[str, Any]:
    """A Telegram callback_query update for a button press."""
    return {
        "update_id": update_id,
        "callback_query": {
            "id": f"cq{update_id}",
            "from": {"id": user_id, "is_bot": False},
            "data": data,
            "message": {"message_id": 1, "chat": {"id": user_id, "type": "private"}},
        },
    }


def text_msg(text: str, user_id: int = OWNER_ID, update_id: int = 1) -> dict[str, Any]:
    return {
        "update_id": update_id,
        "message": {
            "message_id": update_id,
            "from": {"id": user_id, "is_bot": False},
            "chat": {"id": user_id, "type": "private"},
            "text": text,
        },
    }


def button(keyboard: list[list[dict[str, str]]], startswith: str) -> str:
    for row in keyboard:
        for b in row:
            if b["callback_data"].startswith(startswith):
                return b["callback_data"]
    raise AssertionError(f"no button starting {startswith!r}")
