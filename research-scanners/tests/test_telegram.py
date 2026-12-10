import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path

import httpx
import pytest

from conftest import NOW, TelegramMock
from core.models import Kind, RunResult, Status
from core.state import StateDB
from helpers import rec, scored
from outputs.telegram import (
    BotContext,
    TelegramClient,
    TelegramError,
    WorkBot,
    card_keyboard,
    format_card,
    send_digest,
)

ALLOWED = 4242
STRANGER = 9999
TOKEN = "123456:MOCK-TOKEN-NOT-REAL"


@dataclass
class Env:
    bot: WorkBot
    tg: TelegramMock
    db: StateDB
    tmp: Path
    calls: list[str] = field(default_factory=list)


@pytest.fixture
def env(tmp_path: Path) -> Iterator[Env]:
    tg = TelegramMock()
    db = StateDB(tmp_path / "s.db")
    calls: list[str] = []
    ctx = BotContext(
        allowed_user_id=ALLOWED,
        db=db,
        kanban_dir=tmp_path / "kanban-agents" / "inbox",
        bookmarks_file=tmp_path / "Research" / "Bookmarks.md",
        run_grants=lambda topic: calls.append(f"grants:{topic}") or "0 items",  # type: ignore[func-returns-value]
        run_cfps=lambda: calls.append("cfps") or "0 items",  # type: ignore[func-returns-value]
        status_text=lambda: "all good",
        clock=lambda: NOW,
    )
    e = Env(WorkBot(TelegramClient(TOKEN, transport=tg.transport()), ctx), tg, db, tmp_path, calls)
    yield e
    db.close()


def msg(text: str, user: int = ALLOWED, chat_type: str = "private") -> dict[str, object]:
    return {
        "update_id": 1,
        "message": {
            "message_id": 5,
            "text": text,
            "from": {"id": user},
            "chat": {"id": user, "type": chat_type},
        },
    }


def press(data: str, user: int = ALLOWED) -> dict[str, object]:
    return {
        "update_id": 2,
        "callback_query": {
            "id": "cb1",
            "data": data,
            "from": {"id": user},
            "message": {"message_id": 77, "chat": {"id": user}},
        },
    }


def stored_item(db: StateDB) -> str:
    sr = scored(rec(url="https://example.org/mock/bot"))
    db.upsert_item(sr, "2026-12-10T07:00:00Z")
    return sr.item_id


def test_commands_from_allowlisted_user(env: Env) -> None:
    assert env.bot.handle_update(msg("/grants family therapy")) == "grants:0 items"
    assert env.bot.handle_update(msg("/grants")) == "grants:0 items"
    assert env.bot.handle_update(msg("/cfps@MockBot")) == "cfps:0 items"
    assert env.bot.handle_update(msg("/status")) == "status"
    assert env.bot.handle_update(msg("/help")) == "help"
    assert env.bot.handle_update(msg("hello")) == "unknown"
    assert env.calls == ["grants:family therapy", "grants:None", "cfps"]


def test_topic_is_length_limited_and_escaped(env: Env) -> None:
    env.bot.handle_update(msg("/grants <b>" + "x" * 200))
    topic = env.calls[0].removeprefix("grants:")
    assert len(topic) == 80
    assert "<b>" not in env.tg.sent()[0]["text"]


def test_strangers_and_groups_are_ignored(env: Env) -> None:
    assert env.bot.handle_update(msg("/grants", user=STRANGER)) == "ignored:not-allowlisted"
    assert env.bot.handle_update(msg("/cfps", chat_type="group")) == "ignored:not-private"
    assert env.bot.handle_update({"update_id": 3}) == "ignored:no-message"
    assert env.calls == []
    assert env.tg.sent() == []  # nothing is ever sent to a stranger


def test_kanban_high_and_moderate_callbacks_write_handoffs(env: Env) -> None:
    item = stored_item(env.db)
    assert env.bot.handle_update(press(f"kh:{item}")) == "kanban_high"
    data = json.loads((env.tmp / "kanban-agents/inbox" / f"rs-{item}.json").read_text())
    assert data["priority"] == "High" and data["source"]["url"] == "https://example.org/mock/bot"
    assert env.bot.handle_update(press(f"km:{item}")) == "kanban_moderate"
    data = json.loads((env.tmp / "kanban-agents/inbox" / f"rs-{item}.json").read_text())
    assert data["priority"] == "Moderate"
    answers = env.tg.sent("answerCallbackQuery")
    assert answers[0]["text"] == "Added to Kanban (High)"
    edits = env.tg.sent("editMessageReplyMarkup")
    assert edits[0]["reply_markup"]["inline_keyboard"][0][0]["callback_data"] == "noop"
    actions = env.db.conn.execute("SELECT action, user_id FROM actions").fetchall()
    assert [tuple(a) for a in actions] == [("kanban_high", ALLOWED), ("kanban_moderate", ALLOWED)]


def test_bookmark_and_dismiss_callbacks(env: Env) -> None:
    item = stored_item(env.db)
    assert env.bot.handle_update(press(f"bm:{item}")) == "bookmark"
    assert item in (env.tmp / "Research" / "Bookmarks.md").read_text()
    assert env.bot.handle_update(press(f"dx:{item}")) == "dismiss"
    info = env.db.seen(item)
    assert info is not None and info.user_action == "dismiss"


def test_callback_from_stranger_changes_nothing(env: Env) -> None:
    item = stored_item(env.db)
    assert env.bot.handle_update(press(f"kh:{item}", user=STRANGER)) == "rejected:not-allowlisted"
    assert env.tg.sent("answerCallbackQuery")[0]["text"] == "Not authorised"
    assert not (env.tmp / "kanban-agents").exists()
    assert env.db.conn.execute("SELECT COUNT(*) FROM actions").fetchone()[0] == 0


@pytest.mark.parametrize("data", ["kh:../../etc", "zz:0123456789abcdef", "kh:0123456789ABCDEF", ""])
def test_bad_callback_data_rejected(env: Env, data: str) -> None:
    assert env.bot.handle_update(press(data)) == "rejected:bad-data"


def test_unknown_item_and_noop(env: Env) -> None:
    assert env.bot.handle_update(press("kh:0123456789abcdef")) == "rejected:unknown-item"
    assert env.bot.handle_update(press("noop")) == "noop"


def test_cards_buttons_and_send_digest(env: Env) -> None:
    keyboard = card_keyboard("0123456789abcdef")
    labels = [b["text"] for row in keyboard for b in row]
    assert labels == ["Add to Kanban (High)", "Add to Kanban (Moderate)", "Bookmark", "Dismiss"]
    assert all(len(b["callback_data"].encode()) <= 64 for row in keyboard for b in row)
    hi = scored(rec(title="Good <fit>", url="https://example.org/mock/a?x=1&y=2"), 4)
    lo = scored(rec(title="Weak fit", url="https://example.org/mock/b"), 1)
    lo_closing = scored(
        rec(title="Weak but closing", url="https://example.org/mock/c"), 1, Status.CLOSING_SOON
    )
    card = format_card(hi, NOW)
    assert "Good &lt;fit&gt;" in card and 'href="https://example.org/mock/a?x=1&amp;y=2"' in card
    res = RunResult(Kind.GRANT, "2026-12-10T07:00:00Z", [lo_closing, hi, lo])
    sent = send_digest(env.bot.client, ALLOWED, res, NOW, None, min_fit=3, max_cards=8)
    assert sent == 2  # low-fit item skipped unless closing soon
    msgs = env.tg.sent()
    assert len(msgs) == 3 and "reply_markup" not in msgs[0]
    assert all(m["chat_id"] == ALLOWED for m in msgs)


def test_client_errors_never_leak_token() -> None:
    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    c = TelegramClient(TOKEN, transport=httpx.MockTransport(boom))
    with pytest.raises(TelegramError) as ei:
        c.call("getMe")
    assert "MOCK-TOKEN" not in str(ei.value)
    deny = TelegramClient(
        TOKEN,
        transport=httpx.MockTransport(
            lambda r: httpx.Response(401, json={"ok": False, "description": "Unauthorized"})
        ),
    )
    with pytest.raises(TelegramError, match="Unauthorized"):
        deny.call("getMe")
    with pytest.raises(TelegramError):
        TelegramClient("")


def test_serve_forever_processes_updates_then_stops(env: Env) -> None:
    env.tg.updates = [[msg("/status"), msg("/cfps", user=STRANGER)]]
    rounds = iter([False, True])
    env.bot.serve_forever(stop=lambda: next(rounds))
    getupdates = env.tg.sent("getUpdates")
    assert len(getupdates) == 1
    assert [m["text"] for m in env.tg.sent()] == ["all good"]
