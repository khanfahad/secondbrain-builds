"""LLM backends. Local Ollama for routine work; Anthropic or Gemini only via the router.

HTTP goes through a small injectable ``Transport`` so tests never touch a network.
"""

from __future__ import annotations

import json
import re
import urllib.request
from collections.abc import Callable
from typing import Any, Literal, Protocol
from urllib.parse import urlparse

Transport = Callable[[str, dict[str, Any] | None, dict[str, str], float], dict[str, Any]]

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


class LLMError(RuntimeError):
    pass


class LLMBackend(Protocol):
    name: str
    kind: Literal["local", "cloud"]

    def generate_json(self, system: str, prompt: str, schema: dict[str, Any]) -> dict[str, Any]: ...


def _check_url(url: str) -> None:
    if urlparse(url).scheme not in {"http", "https"}:
        raise LLMError(f"refusing non-http(s) URL scheme: {url!r}")


def urllib_transport(
    url: str, payload: dict[str, Any] | None, headers: dict[str, str], timeout: float
) -> dict[str, Any]:
    """POST JSON (or GET when ``payload`` is None) with the stdlib.
    Loopback calls bypass any HTTP proxy."""
    _check_url(url)
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json", **headers},
        method="GET" if payload is None else "POST",
    )
    host = urlparse(url).hostname or ""
    handlers: list[urllib.request.BaseHandler] = []
    if host in LOOPBACK_HOSTS:
        handlers.append(urllib.request.ProxyHandler({}))
    opener = urllib.request.build_opener(*handlers)
    try:
        with opener.open(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8")
    except Exception as exc:  # network errors become LLMError for callers
        raise LLMError(f"{type(exc).__name__} calling {urlparse(url).netloc}") from exc
    try:
        parsed = json.loads(body)
    except json.JSONDecodeError as exc:
        raise LLMError("backend returned non-JSON") from exc
    if not isinstance(parsed, dict):
        raise LLMError("backend returned unexpected JSON")
    return parsed


def extract_json_object(text: str) -> dict[str, Any]:
    """Parse a JSON object from model text, tolerating code fences or prose around it."""
    text = text.strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.DOTALL)
    if fenced:
        text = fenced.group(1)
    else:
        start, end = text.find("{"), text.rfind("}")
        if start != -1 and end > start:
            text = text[start : end + 1]
    try:
        obj = json.loads(text)
    except json.JSONDecodeError as exc:
        raise LLMError("model output was not valid JSON") from exc
    if not isinstance(obj, dict):
        raise LLMError("model output was not a JSON object")
    return obj


class OllamaClient:
    kind: Literal["local", "cloud"] = "local"

    def __init__(
        self,
        base_url: str,
        model: str,
        *,
        embed_model: str = "",
        timeout: float = 120.0,
        transport: Transport = urllib_transport,
    ) -> None:
        _check_url(base_url)
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.embed_model = embed_model
        self.timeout = timeout
        self._transport = transport
        self.name = f"ollama:{model or 'unset'}"

    @property
    def is_loopback(self) -> bool:
        return (urlparse(self.base_url).hostname or "") in LOOPBACK_HOSTS

    def generate_json(self, system: str, prompt: str, schema: dict[str, Any]) -> dict[str, Any]:
        if not self.model:
            raise LLMError("OLLAMA_MODEL is not set")
        payload = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": prompt},
            ],
            "format": schema,
            "stream": False,
            "options": {"temperature": 0},
        }
        resp = self._transport(f"{self.base_url}/api/chat", payload, {}, self.timeout)
        content = (resp.get("message") or {}).get("content", "")
        if not isinstance(content, str):
            raise LLMError("unexpected Ollama response shape")
        return extract_json_object(content)

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not self.embed_model:
            raise LLMError("OLLAMA_EMBED_MODEL is not set")
        resp = self._transport(
            f"{self.base_url}/api/embed",
            {"model": self.embed_model, "input": texts},
            {},
            self.timeout,
        )
        vectors = resp.get("embeddings")
        if not isinstance(vectors, list):
            raise LLMError("unexpected Ollama embed response")
        return [[float(x) for x in v] for v in vectors]

    def list_models(self) -> list[str]:
        resp = self._transport(f"{self.base_url}/api/tags", None, {}, 10.0)
        return [m.get("name", "") for m in resp.get("models", []) if isinstance(m, dict)]


class AnthropicClient:
    kind: Literal["local", "cloud"] = "cloud"
    API_URL = "https://api.anthropic.com/v1/messages"

    def __init__(
        self,
        api_key: str,
        model: str,
        *,
        timeout: float = 120.0,
        transport: Transport = urllib_transport,
    ) -> None:
        if not api_key or not model:
            raise LLMError("Anthropic escalation needs ANTHROPIC_API_KEY and CLOUD_MODEL")
        self._key = api_key
        self.model = model
        self.timeout = timeout
        self._transport = transport
        self.name = f"anthropic:{model}"

    def generate_json(self, system: str, prompt: str, schema: dict[str, Any]) -> dict[str, Any]:
        payload = {
            "model": self.model,
            "max_tokens": 2048,
            "system": system
            + "\n\nReply with one JSON object matching this schema:\n"
            + json.dumps(schema),
            "messages": [{"role": "user", "content": prompt}],
        }
        headers = {"x-api-key": self._key, "anthropic-version": "2023-06-01"}
        resp = self._transport(self.API_URL, payload, headers, self.timeout)
        blocks = resp.get("content") or []
        text = "".join(b.get("text", "") for b in blocks if isinstance(b, dict))
        return extract_json_object(text)


class GeminiClient:
    kind: Literal["local", "cloud"] = "cloud"
    API_BASE = "https://generativelanguage.googleapis.com/v1beta/models"

    def __init__(
        self,
        api_key: str,
        model: str,
        *,
        timeout: float = 120.0,
        transport: Transport = urllib_transport,
    ) -> None:
        if not api_key or not model:
            raise LLMError("Gemini escalation needs GEMINI_API_KEY and CLOUD_MODEL")
        self._key = api_key
        self.model = model
        self.timeout = timeout
        self._transport = transport
        self.name = f"gemini:{model}"

    def generate_json(self, system: str, prompt: str, schema: dict[str, Any]) -> dict[str, Any]:
        payload = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0},
        }
        url = f"{self.API_BASE}/{self.model}:generateContent"
        resp = self._transport(url, payload, {"x-goog-api-key": self._key}, self.timeout)
        try:
            text = resp["candidates"][0]["content"]["parts"][0]["text"]
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMError("unexpected Gemini response shape") from exc
        return extract_json_object(str(text))
