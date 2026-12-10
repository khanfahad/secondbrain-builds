"""Work bot: allowlist, forged buttons, bot separation, metadata-only alerts and the
outbound PHI guard."""

from __future__ import annotations

import pytest

from kanban_core.phi import PHIBlocked, PHIScanner
from telegram_bot.bot import BotConfigError, check_bot_separation
from telegram_bot.callbacks import BadCallback, CallbackCodec
from telegram_bot.client import TelegramClient, TelegramError
from telegram_bot.render import OutboundGuard
from tests.conftest import (
    FAMILY_TOKEN,
    OWNER_ID,
    SIGNING_KEY,
    STRANGER_ID,
    WORK_TOKEN,
    Env,
    button,
    make_item,
    press,
    text_msg,
)


def _one_proposal(env: Env):
    app = env.app()
    env.drop(make_item("t1", body="Private body BODYMARKER that must stay off Telegram."))
    app.pipeline().run_once()
    (p,) = app.state.pending_proposals()
    return app, p


def test_alert_is_metadata_only_with_the_four_buttons(env: Env) -> None:
    _app, _p = _one_proposal(env)
    (msg,) = env.telegram.sent()
    assert msg["chat_id"] == OWNER_ID
    assert "BODYMARKER" not in env.telegram.all_bytes()
    for needle in ("Alex Example", "Meeting next week", "moderate", "Reply with the requested"):
        assert needle in msg["text"]
    labels = [b["text"] for row in msg["reply_markup"]["inline_keyboard"] for b in row]
    joined = " ".join(labels)
    for want in ("Approve", "U", "H", "M", "L", "Reject", "View Draft"):
        assert want in joined
    for row in msg["reply_markup"]["inline_keyboard"]:
        for b in row:
            assert len(b["callback_data"].encode()) <= 64


def test_unauthorized_user_is_ignored_completely(env: Env) -> None:
    app, p = _one_proposal(env)
    bot = app.bot()
    approve = button(env.telegram.last_keyboard(), "ap|")
    before = len(env.telegram.requests)

    bot.handle_update(press(approve, user_id=STRANGER_ID))
    bot.handle_update(text_msg("hello", user_id=STRANGER_ID))
    # Right user id but in a group chat: also ignored.
    group = press(approve)
    group["callback_query"]["message"]["chat"] = {"id": -100123, "type": "group"}
    bot.handle_update(group)
    # A bot account with the owner's id: ignored.
    impostor = press(approve)
    impostor["callback_query"]["from"]["is_bot"] = True
    bot.handle_update(impostor)

    assert bot.unauthorized_updates == 4
    assert len(env.telegram.requests) == before  # not even an answer goes back
    assert app.state.get_proposal(p.proposal_id).status == "pending"
    assert app.kanban.read().find_card(p.proposal_id) is None


def test_forged_or_edited_buttons_do_nothing(env: Env) -> None:
    app, p = _one_proposal(env)
    bot = app.bot()
    real = button(env.telegram.last_keyboard(), "ap|")
    op, pid, arg, mac = real.split("|")
    forged = [
        f"{op}|{pid}|{arg}|{'0' * len(mac)}",  # wrong MAC
        f"ct|{pid}|U|{mac}",  # MAC from another button
        f"ap|{pid}|",  # no MAC
        "garbage",
        CallbackCodec("x" * 40).encode("ap", pid),  # signed with another key
    ]
    for i, data in enumerate(forged):
        bot.handle_update(press(data, update_id=100 + i))
    answers = env.telegram.sent("answerCallbackQuery")
    assert len(answers) == len(forged)
    assert all("isn't valid" in a["text"] for a in answers)
    assert app.state.get_proposal(p.proposal_id).status == "pending"


def test_codec_limits() -> None:
    c = CallbackCodec(SIGNING_KEY)
    assert c.decode(c.encode("ap", "abc123def456")).proposal_id == "abc123def456"
    with pytest.raises(BadCallback):
        c.encode("zz", "abc")
    with pytest.raises(BadCallback):
        c.encode("ap", "a|b")
    with pytest.raises(BadCallback):
        c.encode("ap", "x" * 60)


def test_work_bot_must_be_separate_from_family_bot(env: Env) -> None:
    check_bot_separation(WORK_TOKEN, FAMILY_TOKEN)
    check_bot_separation(WORK_TOKEN, "")
    with pytest.raises(BotConfigError):
        check_bot_separation(WORK_TOKEN, WORK_TOKEN)
    # Same bot id with a rotated secret is still the same bot.
    same_bot = WORK_TOKEN.split(":")[0] + ":ANOTHER_secret_but_same_bot_id_xxxxxx"
    with pytest.raises(BotConfigError):
        check_bot_separation(WORK_TOKEN, same_bot)
    with pytest.raises(BotConfigError):
        env.app(telegram_family_bot_token=WORK_TOKEN)


def test_client_rejects_bad_tokens_and_never_leaks_them() -> None:
    with pytest.raises(TelegramError):
        TelegramClient("not-a-token")

    def broken(url: str, payload: dict, timeout: float) -> dict:  # type: ignore[type-arg]
        raise TelegramError("Telegram request failed: URLError")

    client = TelegramClient(WORK_TOKEN, broken)
    with pytest.raises(TelegramError) as exc:
        client.send_message(OWNER_ID, "hi")
    assert WORK_TOKEN not in str(exc.value)


def test_outbound_guard_blocks_phi_in_any_message() -> None:
    g = OutboundGuard(PHIScanner())
    assert g.check("Weekly digest is ready") == "Weekly digest is ready"
    for text in ("re: session notes", "DOB: 01/02/1990", "SSN 123-45-6789", "dx F41.1"):
        with pytest.raises(PHIBlocked):
            g.check(text)
    with pytest.raises(PHIBlocked):
        g.check("secret BODY", forbidden=("BODY",))


def test_alert_with_phi_in_subject_is_reduced_to_a_ref(env: Env) -> None:
    # A non-clinical item whose LLM-written next step trips the scanner is scrubbed
    # before it is stored, and the alert text is still checked again on the way out.
    env.local.responses["TriageLLMOutput"] = {
        "tier": "high",
        "rationale": "Mentions the treatment plan.",
        "next_step": "Send the treatment plan",
        "draft_reply": "Here is the treatment plan.",
        "confidence": 0.5,
    }
    _app, p = _one_proposal(env)
    assert p.next_step == "Review this item." and p.draft_reply is None
    assert "treatment plan" not in env.telegram.all_bytes().lower()


def test_view_draft_shows_draft_and_stage_button_but_sends_nothing(env: Env) -> None:
    app, p = _one_proposal(env)
    bot = app.bot()
    bot.handle_update(press(button(env.telegram.last_keyboard(), "vd|"), update_id=5))
    assert "Draft reply (not sent)" in env.telegram.texts()[-1]
    bot.handle_update(press(button(env.telegram.last_keyboard(), "ds|"), update_id=6))
    assert (app.state.drafts_dir / f"{p.proposal_id}.eml").exists()
    assert app.state.get_proposal(p.proposal_id).draft_staged


def test_poll_loop_tracks_offset_and_survives_bad_updates(env: Env) -> None:
    app, p = _one_proposal(env)
    approve = button(env.telegram.last_keyboard(), "ap|")
    env.telegram.update_batches = [
        [press("garbage", update_id=10), press(approve, user_id=STRANGER_ID, update_id=11)],
        [press(approve, update_id=12)],
    ]
    app.bot().poll_forever(stop_after=3)
    assert app.state.get_kv("telegram_offset") == 13
    assert app.state.get_proposal(p.proposal_id).status == "approved"
