"""Shared test helpers. All HTTP is mocked with httpx.MockTransport: no live internet."""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

ROOT = Path(__file__).resolve().parent.parent
FIX = Path(__file__).resolve().parent / "fixtures"
NOW = datetime(2026, 12, 10, 7, 0, tzinfo=UTC)  # 10:00 in Doha


def fixture_text(name: str) -> str:
    return (FIX / name).read_text(encoding="utf-8", errors="replace")


def fixture_bytes(name: str) -> bytes:
    return (FIX / name).read_bytes()


@dataclass
class Router:
    """Maps (METHOD, URL) -> (status, body). Unknown URLs return 404.
    robots.txt is 404 (= allowed) unless a host is listed in `disallow_hosts`."""

    routes: dict[tuple[str, str], tuple[int, bytes | str]] = field(default_factory=dict)
    disallow_hosts: set[str] = field(default_factory=set)
    calls: list[httpx.Request] = field(default_factory=list)
    raise_for: dict[str, type[Exception]] = field(default_factory=dict)
    sequences: dict[tuple[str, str], list[tuple[int, bytes | str]]] = field(default_factory=dict)

    def add(self, url: str, body: bytes | str, status: int = 200, method: str = "GET") -> Router:
        self.routes[(method, url)] = (status, body)
        return self

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.calls.append(request)
        url = str(request.url)
        if url in self.raise_for:
            raise self.raise_for[url]("mock failure", request=request)  # type: ignore[call-arg]
        if request.url.path == "/robots.txt":
            if request.url.host in self.disallow_hosts:
                return httpx.Response(200, text="User-agent: *\nDisallow: /\n")
            return httpx.Response(404, text="")
        key = (request.method, url)
        if self.sequences.get(key):
            status, body = self.sequences[key].pop(0)
        else:
            status, body = self.routes.get(key, (404, "not found"))
        return httpx.Response(status, content=body.encode() if isinstance(body, str) else body)

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)

    def urls(self, method: str = "GET") -> list[str]:
        return [str(r.url) for r in self.calls if r.method == method]


def ollama_transport(
    response: dict[str, Any] | str | None = None,
    models: list[str] | None = None,
    online: bool = True,
    status: int = 200,
) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        if not online:
            raise httpx.ConnectError("connection refused", request=request)
        if request.url.path == "/api/tags":
            names = models if models is not None else ["secondbrain-summarizer:latest"]
            return httpx.Response(200, json={"models": [{"name": n} for n in names]})
        if request.url.path == "/api/generate":
            if status != 200:
                return httpx.Response(status, text="error")
            resp = response if response is not None else {"fit_score": 4, "summary": "Fits. Good."}
            payload = resp if isinstance(resp, str) else json.dumps(resp)
            return httpx.Response(
                200, json={"model": "secondbrain-summarizer", "response": payload}
            )
        return httpx.Response(404)

    return httpx.MockTransport(handler)


@dataclass
class TelegramMock:
    calls: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    updates: list[list[dict[str, Any]]] = field(default_factory=list)

    def handler(self, request: httpx.Request) -> httpx.Response:
        method = request.url.path.rsplit("/", 1)[-1]
        body = json.loads(request.content or b"{}")
        self.calls.append((method, body))
        if method == "getMe":
            return httpx.Response(200, json={"ok": True, "result": {"username": "mock_work_bot"}})
        if method == "getUpdates":
            batch = self.updates.pop(0) if self.updates else []
            return httpx.Response(200, json={"ok": True, "result": batch})
        return httpx.Response(200, json={"ok": True, "result": {"message_id": len(self.calls)}})

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)

    def sent(self, method: str = "sendMessage") -> list[dict[str, Any]]:
        return [b for m, b in self.calls if m == method]


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A throwaway bundle home: real config/ files, temp state + vault + kanban dirs."""
    h = tmp_path / "home"
    shutil.copytree(ROOT / "config", h / "config")
    vault = tmp_path / "vault"
    env = {
        "RS_HOME": str(h),
        "RS_ENV_FILE": str(h / ".env"),
        "RS_STATE_DB": str(tmp_path / "state" / "scanners.db"),
        "RS_OBSIDIAN_GRANTS_DIR": str(vault / "Research" / "Grants"),
        "RS_OBSIDIAN_CFPS_DIR": str(vault / "Research" / "CFPs"),
        "RS_KANBAN_INBOX_DIR": str(vault / "kanban-agents" / "inbox"),
        "RS_MIN_DELAY_SECONDS": "0",
        "TELEGRAM_BOT_TOKEN": "123456:MOCK-TOKEN-NOT-REAL",
        "TELEGRAM_ALLOWED_USER_ID": "4242",
    }
    for k in ("TELEGRAM_CHAT_ID", "RS_OLLAMA_URL", "RS_OLLAMA_MODEL", "RS_CONFIG_DIR"):
        monkeypatch.delenv(k, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    (h / ".env").write_text("# mock env for tests\n", encoding="utf-8")
    return h


def no_sleep(_: float) -> None:
    return None


Clock = Callable[[], datetime]
