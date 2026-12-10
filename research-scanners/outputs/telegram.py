"""Work Bot integration: alert cards with inline buttons, and a long-polling command
loop (/grants [topic], /cfps, /status, /help).

Security: exactly one Telegram user id (TELEGRAM_ALLOWED_USER_ID in .env) is
allowed. Messages from anyone else are ignored; button presses from anyone else
are answered "Not authorised" and change nothing.
"""

from __future__ import annotations

import html
import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx

from core.dates import days_left, doha_today, now_utc, utc_iso
from core.models import Kind, RunResult, ScoredRecord, Status
from core.state import StateDB

from .kanban import write_handoff
from .obsidian import append_bookmark

log = logging.getLogger("research_scanner.telegram")

ACTIONS = {
    "kh": ("kanban_high", "Added to Kanban (High)"),
    "km": ("kanban_moderate", "Added to Kanban (Moderate)"),
    "bm": ("bookmark", "Bookmarked"),
    "dx": ("dismiss", "Dismissed: it won't be shown again"),
}
CALLBACK_RE = re.compile(r"^(kh|km|bm|dx):([0-9a-f]{16})$")
API_BASE = "https://api.telegram.org"


class TelegramError(RuntimeError):
    pass


class TelegramClient:
    def __init__(self, token: str, transport: httpx.BaseTransport | None = None) -> None:
        if not token or ":" not in token:
            raise TelegramError("TELEGRAM_BOT_TOKEN is missing or malformed (set it in .env)")
        self._base = f"{API_BASE}/bot{token}"
        self.client = httpx.Client(timeout=httpx.Timeout(70.0), transport=transport)

    def call(self, method: str, payload: dict[str, Any] | None = None) -> Any:
        try:
            r = self.client.post(f"{self._base}/{method}", json=payload or {})
            data = r.json()
        except (httpx.HTTPError, ValueError) as exc:
            # never include the URL (it contains the token) in errors
            raise TelegramError(f"{method} failed: {type(exc).__name__}") from None
        if not isinstance(data, dict) or not data.get("ok"):
            desc = data.get("description", "unknown error") if isinstance(data, dict) else "?"
            raise TelegramError(f"{method} failed: {desc}")
        return data.get("result")

    def send_message(
        self, chat_id: int, text: str, keyboard: list[list[dict[str, str]]] | None = None
    ) -> Any:
        payload: dict[str, Any] = {
            "chat_id": chat_id,
            "text": text[:4096],
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }
        if keyboard is not None:
            payload["reply_markup"] = {"inline_keyboard": keyboard}
        return self.call("sendMessage", payload)

    def answer_callback(self, callback_id: str, text: str) -> Any:
        return self.call("answerCallbackQuery", {"callback_query_id": callback_id, "text": text})

    def edit_keyboard(
        self, chat_id: int, message_id: int, keyboard: list[list[dict[str, str]]]
    ) -> Any:
        return self.call(
            "editMessageReplyMarkup",
            {
                "chat_id": chat_id,
                "message_id": message_id,
                "reply_markup": {"inline_keyboard": keyboard},
            },
        )

    def get_updates(self, offset: int | None, timeout: int = 50) -> list[dict[str, Any]]:
        payload: dict[str, Any] = {
            "timeout": timeout,
            "allowed_updates": ["message", "callback_query"],
        }
        if offset is not None:
            payload["offset"] = offset
        res = self.call("getUpdates", payload)
        return list(res) if isinstance(res, list) else []

    def close(self) -> None:
        self.client.close()


# ------------------------------------------------------------------- cards
def card_keyboard(item_id: str) -> list[list[dict[str, str]]]:
    return [
        [
            {"text": "Add to Kanban (High)", "callback_data": f"kh:{item_id}"},
            {"text": "Add to Kanban (Moderate)", "callback_data": f"km:{item_id}"},
        ],
        [
            {"text": "Bookmark", "callback_data": f"bm:{item_id}"},
            {"text": "Dismiss", "callback_data": f"dx:{item_id}"},
        ],
    ]


def format_card(sr: ScoredRecord, now: datetime) -> str:
    r = sr.record
    a = sr.assessment
    dl = days_left(r.deadline_date, doha_today(now))
    left = f" ({dl} days left)" if dl is not None else ""
    label = "Grant" if r.kind is Kind.GRANT else "Call for papers"
    return (
        f"<b>{html.escape(sr.status.value)}</b> · {label} · Fit {a.fit_score}/5\n"
        f"<b>{html.escape(r.title)}</b>\n"
        f"Source: {html.escape(r.source_name)}\n"
        f"Deadline: {html.escape(r.deadline_raw)}{left}\n"
        f"Eligibility: {html.escape(r.eligibility_raw)}\n"
        f"{html.escape(a.summary)}\n"
        f'<a href="{html.escape(r.verified_url, quote=True)}">Open source page</a>'
    )


def format_summary(result: RunResult, digest_path: Path | None, topic: str | None) -> str:
    kind = "Grant scan" if result.kind is Kind.GRANT else "Journal CFP scan"
    closing = sum(1 for s in result.items if s.status is Status.CLOSING_SOON)
    new = sum(1 for s in result.items if s.status is Status.NEW)
    lines = [
        f"<b>{kind}{': ' + html.escape(topic) if topic else ''}</b>",
        f"{new} new, {closing} closing soon, {result.dropped_expired} expired dropped.",
    ]
    if digest_path is not None:
        lines.append(f"Digest: {html.escape(digest_path.name)}")
    bad = result.unhealthy_sources
    if bad:
        names = ", ".join(html.escape(s.source_name) for s in bad[:8])
        more = f" and {len(bad) - 8} more" if len(bad) > 8 else ""
        lines.append(f"Sources needing check ({len(bad)}): {names}{more}")
    return "\n".join(lines)


def send_digest(
    client: TelegramClient,
    chat_id: int,
    result: RunResult,
    now: datetime,
    digest_path: Path | None,
    min_fit: int,
    max_cards: int,
    topic: str | None = None,
) -> int:
    client.send_message(chat_id, format_summary(result, digest_path, topic))
    sent = 0
    for sr in result.items:
        if sent >= max_cards:
            break
        if sr.assessment.fit_score < min_fit and sr.status is not Status.CLOSING_SOON:
            continue
        client.send_message(chat_id, format_card(sr, now), card_keyboard(sr.item_id))
        sent += 1
    return sent


# --------------------------------------------------------------------- bot
@dataclass(slots=True)
class BotContext:
    allowed_user_id: int
    db: StateDB
    kanban_dir: Path
    bookmarks_file: Path
    run_grants: Callable[[str | None], str]
    run_cfps: Callable[[], str]
    status_text: Callable[[], str]
    clock: Callable[[], datetime] = now_utc


HELP = (
    "<b>Research scanners</b>\n"
    "/grants: scan all grant sources\n"
    "/grants &lt;topic&gt;: scan for one topic (e.g. /grants family therapy)\n"
    "/cfps: scan the 20 journals for calls for papers\n"
    "/status: source health\n"
    "/help: this message"
)


class WorkBot:
    def __init__(self, client: TelegramClient, ctx: BotContext) -> None:
        self.client = client
        self.ctx = ctx

    def _authorised(self, user: dict[str, Any] | None) -> bool:
        return bool(user) and isinstance(user, dict) and user.get("id") == self.ctx.allowed_user_id

    def handle_update(self, update: dict[str, Any]) -> str:
        """Returns a short outcome code (useful for logs and tests)."""
        if "callback_query" in update:
            return self._handle_callback(update["callback_query"])
        msg = update.get("message")
        if not isinstance(msg, dict):
            return "ignored:no-message"
        if not self._authorised(msg.get("from")):
            log.warning("ignored message from non-allowlisted user")
            return "ignored:not-allowlisted"
        chat = msg.get("chat", {})
        if chat.get("type") != "private":
            return "ignored:not-private"
        chat_id = int(chat["id"])
        text = str(msg.get("text", "")).strip()
        cmd, _, rest = text.partition(" ")
        cmd = cmd.split("@", 1)[0].lower()
        arg: str | None = rest.strip()[:80] or None
        if cmd in ("/start", "/help"):
            self.client.send_message(chat_id, HELP)
            return "help"
        if cmd == "/grants":
            self.client.send_message(
                chat_id,
                "Scanning grant sources"
                + (f" for <i>{html.escape(arg)}</i>" if arg else "")
                + ". Results follow when the scan finishes.",
            )
            return "grants:" + self.ctx.run_grants(arg)
        if cmd == "/cfps":
            self.client.send_message(
                chat_id, "Scanning the journal list. Results follow when done."
            )
            return "cfps:" + self.ctx.run_cfps()
        if cmd == "/status":
            self.client.send_message(chat_id, self.ctx.status_text())
            return "status"
        self.client.send_message(chat_id, "Unknown command.\n\n" + HELP)
        return "unknown"

    def _handle_callback(self, cq: dict[str, Any]) -> str:
        cq_id = str(cq.get("id", ""))
        if not self._authorised(cq.get("from")):
            self.client.answer_callback(cq_id, "Not authorised")
            log.warning("rejected button press from non-allowlisted user")
            return "rejected:not-allowlisted"
        data = str(cq.get("data", ""))
        if data == "noop":
            self.client.answer_callback(cq_id, "Already done")
            return "noop"
        m = CALLBACK_RE.match(data)
        if not m:
            self.client.answer_callback(cq_id, "Unknown action")
            return "rejected:bad-data"
        code, item_id = m.group(1), m.group(2)
        sr = self.ctx.db.get_item(item_id)
        if sr is None:
            self.client.answer_callback(cq_id, "That item is no longer in local state")
            return "rejected:unknown-item"
        action, reply = ACTIONS[code]
        now = self.ctx.clock()
        if code in ("kh", "km"):
            write_handoff(sr, "High" if code == "kh" else "Moderate", self.ctx.kanban_dir, now)
        elif code == "bm":
            append_bookmark(self.ctx.bookmarks_file, sr, now)
        self.ctx.db.record_action(item_id, action, int(cq["from"]["id"]), utc_iso(now))
        self.client.answer_callback(cq_id, reply)
        message = cq.get("message") or {}
        if message.get("message_id") and message.get("chat", {}).get("id"):
            try:
                self.client.edit_keyboard(
                    int(message["chat"]["id"]),
                    int(message["message_id"]),
                    [[{"text": f"✓ {reply}", "callback_data": "noop"}]],
                )
            except TelegramError:
                log.info("could not update the card's buttons (message too old?)")
        return action

    def serve_forever(self, stop: Callable[[], bool] = lambda: False) -> None:
        offset: int | None = None
        backoff = 1.0
        while not stop():
            try:
                updates = self.client.get_updates(offset)
                backoff = 1.0
            except TelegramError as exc:
                log.error("getUpdates: %s", exc)
                time.sleep(backoff)
                backoff = min(60.0, backoff * 2)
                continue
            for up in updates:
                offset = int(up.get("update_id", 0)) + 1
                try:
                    log.info("update handled: %s", self.handle_update(up))
                except Exception:
                    log.exception("update handler failed")
