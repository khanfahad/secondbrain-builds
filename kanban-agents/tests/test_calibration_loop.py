"""Self-learning loop, end to end through the Telegram bot and the executor:

override (tap + reason) -> decision-log.md -> weekly synthesis diff -> approval tap
-> priority-rules.md, plus per-rule graduation and the CALIBRATION_MODE kill switch.
"""

from __future__ import annotations

import itertools

import pytest

from calibration.engine import CalibrationEngine
from calibration.synthesis import build_proposal
from kanban_core.app import App
from kanban_core.cli import synthesize
from kanban_core.models import TriageProposal
from obsidian.decision_log import AppendOnlyViolation, DecisionLog
from obsidian.kanban import parse
from obsidian.rules import parse_rules
from tests.conftest import Env, button, make_item, press, text_msg

pytestmark = pytest.mark.e2e


def _triage(env: Env, app: App, *items: object) -> list[TriageProposal]:
    env.drop(*items)  # type: ignore[arg-type]
    before = {p.proposal_id for p in app.state.all_proposals()}
    app.pipeline().run_once()
    return [p for p in app.state.all_proposals() if p.proposal_id not in before]


def _newsletter(i: int, domain: str = "news.example.com") -> object:
    return make_item(
        f"nl-{domain}-{i}",
        subject=f"Weekly digest {i}",
        body="Highlights this week. Unsubscribe or manage preferences.",
        sender="Digest",
        address=f"digest@{domain}",
    )


_COUNTER = itertools.count(1)


def _update_id() -> int:
    return next(_COUNTER)


def tap(env: Env, app: App, data: str) -> None:
    app.bot().handle_update(press(data, update_id=_update_id()))


def test_approve_files_the_card_and_stages_a_draft_but_never_sends(env: Env) -> None:
    app = env.app()
    (p,) = _triage(env, app, make_item("a1"))
    assert p.mode == "calibrating" and p.draft_reply
    # Nothing touches the board before the tap.
    assert app.kanban.read().find_card(p.proposal_id) is None

    tap(env, app, button(env.telegram.last_keyboard(), "ap|"))
    lane, _card = app.kanban.read().find_card(p.proposal_id)  # type: ignore[misc]
    assert lane.tier == "moderate"
    stored = app.state.get_proposal(p.proposal_id)
    assert stored and stored.status == "approved" and stored.draft_staged
    eml = list(app.state.drafts_dir.glob("*.eml"))
    assert len(eml) == 1 and "X-Unsent: 1" in eml[0].read_text()
    sent_methods = {m for m, _ in env.telegram.requests}
    assert sent_methods <= {"sendMessage", "answerCallbackQuery"}  # no mail API anywhere


def test_override_with_preset_reason_logs_and_resets_streak(env: Env) -> None:
    app = env.app()
    (p,) = _triage(env, app, _newsletter(1))
    assert p.matched_rule_id == "newsletters" and p.tier == "low"
    app.calibration.record_agreement("newsletters")  # pretend a streak of 1 exists

    tap(env, app, button(env.telegram.last_keyboard(), "ct|" + p.proposal_id + "|M"))
    tap(env, app, button(env.telegram.last_keyboard(), "rs|" + p.proposal_id + "|stakes"))

    entries = app.decision_log.entries()
    assert len(entries) == 1
    e = entries[0]
    assert (e.action, e.proposed_tier, e.final_tier, e.reason_code, e.rule_id) == (
        "override",
        "low",
        "moderate",
        "stakes",
        "newsletters",
    )
    assert app.kanban.read().find_card(p.proposal_id)[0].tier == "moderate"  # type: ignore[index]
    cal = app.rules.read().get("newsletters").calibration  # type: ignore[union-attr]
    assert cal.streak == 0 and cal.overrides == 1


def test_reject_with_typed_reason(env: Env) -> None:
    app = env.app()
    (p,) = _triage(env, app, make_item("r1"))
    tap(env, app, button(env.telegram.last_keyboard(), "rj|"))
    tap(env, app, button(env.telegram.last_keyboard(), "rs|" + p.proposal_id + "|other"))
    app.bot().handle_update(text_msg("Someone else owns this one", update_id=_update_id()))
    (e,) = app.decision_log.entries()
    assert e.action == "reject" and e.reason_code == "other"
    assert e.reason_text == "Someone else owns this one"
    assert app.kanban.read().find_card(p.proposal_id) is None  # rejected: not filed


def test_decision_log_is_append_only(env: Env) -> None:
    app = env.app()
    (p,) = _triage(env, app, make_item("l1"))
    log_before = env.layout.decision_log.read_text()
    tap(env, app, button(env.telegram.last_keyboard(), "rj|"))
    tap(env, app, button(env.telegram.last_keyboard(), "rs|" + p.proposal_id + "|handled"))
    log_after = env.layout.decision_log.read_text()
    assert log_after.startswith(log_before)
    missing = DecisionLog(env.root / "nope.md", env.root / "locks")
    with pytest.raises(AppendOnlyViolation):
        missing.append(app.decision_log.entries()[0])


def test_override_to_synthesis_to_approved_rule_diff(env: Env) -> None:
    app = env.app()
    # Three newsletters from the same domain overridden to "moderate", and three
    # items from an unknown domain overridden to "urgent".
    for i in range(3):
        (p,) = _triage(env, app, _newsletter(i))
        tap(env, app, button(env.telegram.last_keyboard(), f"ct|{p.proposal_id}|M"))
        tap(env, app, button(env.telegram.last_keyboard(), f"rs|{p.proposal_id}|sender"))
    for i in range(3):
        item = make_item(f"vip-{i}", subject=f"Board item {i}", address=f"chair{i}@board.example")
        (p,) = _triage(env, app, item)
        assert p.matched_rule_id is None
        tap(env, app, button(env.telegram.last_keyboard(), f"ct|{p.proposal_id}|U"))
        tap(env, app, button(env.telegram.last_keyboard(), f"rs|{p.proposal_id}|stakes"))
    assert len(app.decision_log.entries()) == 6

    rules_before = env.layout.priority_rules.read_text()
    assert synthesize(app) == 0
    # Synthesis proposes; it does not write.
    assert env.layout.priority_rules.read_text() == rules_before
    msg = env.telegram.texts()[-1]
    assert "Proposed rule changes" in msg or "rule" in msg.lower()
    kb = env.telegram.last_keyboard()
    rp_id = button(kb, "rd|").split("|")[1]
    rp = app.state.get_rule_proposal(rp_id)
    assert rp is not None
    assert "-  tier: low" in rp.diff and "+  tier: moderate" in rp.diff
    assert "sender-board-example" in rp.diff
    # Synthesis used only the local model, and only for the summary sentence.
    assert env.cloud.calls == []
    assert "SynthesisSummaryOutput" in env.local.roles()

    tap(env, app, button(kb, "rd|"))
    spec = parse_rules(env.layout.priority_rules.read_text())
    assert spec.get("newsletters").tier == "moderate"  # type: ignore[union-attr]
    new_rule = spec.get("sender-board-example")
    assert new_rule and new_rule.tier == "urgent"
    assert new_rule.match.sender_domains == ["board.example"]
    # Your prose outside the YAML block is untouched.
    head = rules_before.split("```yaml kanban-rules")[0]
    assert env.layout.priority_rules.read_text().startswith(head)
    assert app.state.get_rule_proposal(rp_id).status == "applied"  # type: ignore[union-attr]

    # The next matching item uses the learned rule.
    (p,) = _triage(env, app, make_item("vip-new", address="treasurer@board.example"))
    assert p.matched_rule_id == "sender-board-example" and p.tier == "urgent"


def test_stale_rule_diff_is_refused(env: Env) -> None:
    app = env.app()
    for i in range(3):
        (p,) = _triage(env, app, _newsletter(i))
        tap(env, app, button(env.telegram.last_keyboard(), f"ct|{p.proposal_id}|H"))
        tap(env, app, button(env.telegram.last_keyboard(), f"rs|{p.proposal_id}|skip"))
    synthesize(app)
    kb = env.telegram.last_keyboard()
    # You edit priority-rules.md in Obsidian before approving.
    path = env.layout.priority_rules
    path.write_text(path.read_text() + "\nA note I added.\n")
    edited = path.read_text()
    tap(env, app, button(kb, "rd|"))
    assert path.read_text() == edited  # not overwritten
    answers = env.telegram.sent("answerCallbackQuery")
    assert "precondition_failed" in answers[-1]["text"]


def test_synthesis_evidence_thresholds(env: Env) -> None:
    app = env.app()
    rules = app.rules.read_text()
    assert build_proposal(rules, app.decision_log.entries()) is None
    for i, letter in enumerate("MHM"):  # mixed, but 2 of 3 (0.67) clears the 0.6 share
        (p,) = _triage(env, app, _newsletter(i))
        tap(env, app, button(env.telegram.last_keyboard(), f"ct|{p.proposal_id}|{letter}"))
        tap(env, app, button(env.telegram.last_keyboard(), f"rs|{p.proposal_id}|skip"))
    rp = build_proposal(rules, app.decision_log.entries())
    assert rp is not None and rp.changes == [
        "Rule newsletters: change tier low -> moderate (2 of 3 overrides)"
    ]
    # Two overrides are below the minimum evidence of three: nothing proposed.
    assert build_proposal(rules, app.decision_log.entries()[:2]) is None


def _approve_n(env: Env, app: App, n: int, start: int = 0) -> list[TriageProposal]:
    out = []
    for i in range(start, start + n):
        (p,) = _triage(env, app, _newsletter(i))
        out.append(p)
        if p.mode == "calibrating":
            tap(env, app, button(env.telegram.last_keyboard(), f"ap|{p.proposal_id}"))
    return out


def test_rule_graduates_after_threshold_consecutive_approvals(env: Env) -> None:
    app = env.app(graduation_threshold=10)
    ps = _approve_n(env, app, 10)
    assert all(p.mode == "calibrating" for p in ps)
    cal = app.rules.read().get("newsletters").calibration  # type: ignore[union-attr]
    assert cal.mode == "autonomous" and cal.streak == 10 and cal.graduated_at is not None
    # Other rules are still calibrating: graduation is per rule.
    assert app.calibration.modes(app.rules.read())["deadline-today"] == "calibrating"

    # The 11th newsletter is filed without waiting for a tap...
    (p,) = _approve_n(env, app, 1, start=10)
    stored = app.state.get_proposal(p.proposal_id)
    assert stored and stored.status == "auto_filed"
    assert app.kanban.read().find_card(stored.proposal_id)[0].tier == "low"  # type: ignore[index]
    # ...the alert says so and offers no Approve button, only change/reject...
    kb = env.telegram.last_keyboard()
    assert not any(b["callback_data"].startswith("ap|") for row in kb for b in row)
    # ...and drafts are still never staged without a tap.
    assert not stored.draft_staged
    assert not (app.state.drafts_dir / f"{stored.proposal_id}.eml").exists()

    # One override demotes the rule straight back to calibrating.
    tap(env, app, button(kb, f"ct|{stored.proposal_id}|H"))
    tap(env, app, button(env.telegram.last_keyboard(), f"rs|{stored.proposal_id}|deadline"))
    cal = app.rules.read().get("newsletters").calibration  # type: ignore[union-attr]
    assert cal.mode == "calibrating" and cal.streak == 0
    (p,) = _triage(env, app, _newsletter(99))
    assert p.mode == "calibrating"


def test_override_mid_streak_resets_progress(env: Env) -> None:
    app = env.app(graduation_threshold=3)
    _approve_n(env, app, 2)
    (p,) = _triage(env, app, _newsletter(50))
    tap(env, app, button(env.telegram.last_keyboard(), f"ct|{p.proposal_id}|M"))
    tap(env, app, button(env.telegram.last_keyboard(), f"rs|{p.proposal_id}|skip"))
    _approve_n(env, app, 2, start=60)
    cal = app.rules.read().get("newsletters").calibration  # type: ignore[union-attr]
    assert cal.mode == "calibrating" and cal.streak == 2
    _approve_n(env, app, 1, start=70)
    assert app.rules.read().get("newsletters").calibration.mode == "autonomous"  # type: ignore[union-attr]


def test_handled_rejection_does_not_count_against_the_rule(env: Env) -> None:
    app = env.app(graduation_threshold=3)
    _approve_n(env, app, 2)
    (p,) = _triage(env, app, _newsletter(40))
    tap(env, app, button(env.telegram.last_keyboard(), f"rj|{p.proposal_id}"))
    tap(env, app, button(env.telegram.last_keyboard(), f"rs|{p.proposal_id}|handled"))
    assert app.rules.read().get("newsletters").calibration.streak == 2  # type: ignore[union-attr]


def test_calibration_mode_zero_is_a_kill_switch(env: Env) -> None:
    app = env.app(graduation_threshold=2)
    _approve_n(env, app, 2)
    assert app.rules.read().get("newsletters").calibration.mode == "autonomous"  # type: ignore[union-attr]
    off = env.app(graduation_threshold=2, calibration_mode=False)
    (p,) = _triage(env, off, _newsletter(30))
    assert p.mode == "calibrating"
    assert off.kanban.read().find_card(p.proposal_id) is None


def test_executor_refuses_autonomous_filing_for_an_ungraduated_rule(env: Env) -> None:
    """Even if the rules file is hand-edited to say autonomous, the streak must back it."""
    app = env.app(graduation_threshold=10)
    text = env.layout.priority_rules.read_text()
    marker = "- id: newsletters"
    head, tail = text.split(marker)
    env.layout.priority_rules.write_text(
        head + marker + tail.replace("mode: calibrating", "mode: autonomous", 1)
    )
    (p,) = _triage(env, app, _newsletter(1))
    assert p.mode == "calibrating"
    assert app.kanban.read().find_card(p.proposal_id) is None


def test_engine_threshold_is_configurable(env: Env) -> None:
    app = env.app()
    eng = CalibrationEngine(app.rules, threshold=1)
    eng.record_agreement("deadline-today")
    assert eng.mode_for_rule(app.rules.read().get("deadline-today")) == "autonomous"
    assert eng.record_agreement(None) is None
    assert eng.record_agreement("no-such-rule") is None


def test_board_card_holds_metadata_only(env: Env) -> None:
    app = env.app()
    item = make_item("m1", body="The body text BODYMARKER should never be on a card.")
    (p,) = _triage(env, app, item)
    tap(env, app, button(env.telegram.last_keyboard(), "ap|"))
    board = parse(env.layout.board.read_text())
    assert "BODYMARKER" not in env.layout.board.read_text()
    assert board.find_card(p.proposal_id) is not None
