"""Minimal Telegram Bot API client (stdlib only, injectable transport for tests)."""

from __future__ import annotations

import json
import re
import urllib.request
from collections.abc import Callable
from typing import Any

TelegramTransport = Callable[[str, dict[str, Any], float], dict[str, Any]]

TOKEN_RE = re.compile(r"^\d{5,15}:[A-Za-z0-9_-]{30,}$")


class TelegramError(RuntimeError):
    pass


def urllib_telegram_transport(url: str, payload: dict[str, Any], timeout: float) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except Exception as exc:
        # Never include the URL: it contains the bot token.
        raise TelegramError(f"Telegram request failed: {type(exc).__name__}") from exc
    if not isinstance(data, dict) or not data.get("ok"):
        raise TelegramError("Telegram API returned an error")
    return data


class TelegramClient:
    BASE = "https://api.telegram.org"

    def __init__(
        self, token: str, transport: TelegramTransport = urllib_telegram_transport
    ) -> None:
        if not TOKEN_RE.match(token or ""):
            raise TelegramError("TELEGRAM_WORK_BOT_TOKEN is missing or malformed")
        self._token = token
        self._transport = transport

    def call(self, method: str, payload: dict[str, Any], timeout: float = 30.0) -> Any:
        url = f"{self.BASE}/bot{self._token}/{method}"
        return self._transport(url, payload, timeout).get("result")

    def send_message(
        self, chat_id: int, text: str, keyboard: list[list[dict[str, str]]] | None = None
    ) -> Any:
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "text": text,
            "disable_web_page_preview": True,
        }
        if keyboard:
            payload["reply_markup"] = {"inline_keyboard": keyboard}
        return self.call("sendMessage", payload)

    def edit_message(
        self,
        chat_id: int,
        message_id: int,
        text: str,
        keyboard: list[list[dict[str, str]]] | None = None,
    ) -> Any:
        payload: dict[str, Any] = {"chat_id": chat_id, "message_id": message_id, "text": text}
        payload["reply_markup"] = {"inline_keyboard": keyboard or []}
        return self.call("editMessageText", payload)

    def answer_callback(self, callback_id: str, text: str = "") -> Any:
        return self.call(
            "answerCallbackQuery", {"callback_query_id": callback_id, "text": text[:180]}
        )

    def get_updates(self, offset: int | None, timeout: int = 50) -> list[dict[str, Any]]:
        payload: dict[str, Any] = {
            "timeout": timeout,
            "allowed_updates": ["message", "callback_query"],
        }
        if offset is not None:
            payload["offset"] = offset
        result = self.call("getUpdates", payload, timeout=timeout + 10)
        return list(result or [])
