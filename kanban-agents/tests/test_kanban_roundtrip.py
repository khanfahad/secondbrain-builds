"""Kanban board parsing and writing: byte-exact round trips, no clobbered manual edits,
atomic writes and concurrent-edit safety."""

from __future__ import annotations

import os
import threading
from pathlib import Path

import pytest

from obsidian import kanban
from obsidian.atomic import ConcurrentEditError, atomic_write_text, optimistic_update, read_exact
from obsidian.kanban import DEFAULT_BOARD, KanbanStore, parse, render

FIXTURES = Path(__file__).parent / "fixtures"
BOARDS = sorted(FIXTURES.glob("board_*.md"))
TEMPLATE = Path(__file__).parents[1] / "obsidian" / "templates" / "Kanban" / "Triage.md"


@pytest.mark.parametrize("path", [*BOARDS, TEMPLATE], ids=lambda p: p.name)
def test_render_parse_is_byte_identical(path: Path) -> None:
    text = read_exact(path)
    assert render(parse(text)) == text


@pytest.mark.parametrize(
    "text",
    [
        "",
        "no lanes at all\n",
        "---\nkanban-plugin: board\n---\n",
        "## urgent",  # no trailing newline
        "## low\n- [ ] a\n  continuation with spaces\n- [ ] b\n",
        "---\nunterminated frontmatter\n## urgent\n",
        DEFAULT_BOARD,
    ],
)
def test_round_trip_edge_cases(text: str) -> None:
    assert render(parse(text)) == text


def test_lanes_map_to_tiers() -> None:
    b = parse(read_exact(FIXTURES / "board_manual_edits.md"))
    assert [lane.tier for lane in b.lanes][:4] == ["urgent", "high", "moderate", "low"]
    assert b.lanes[4].tier is None  # "Someday (my own lane)" is left alone
    nf = parse(read_exact(FIXTURES / "board_no_frontmatter.md"))
    assert [lane.tier for lane in nf.lanes] == ["urgent", "high"]


def test_move_only_touches_the_agent_card(tmp_path: Path) -> None:
    original = read_exact(FIXTURES / "board_manual_edits.md")
    board = parse(original)
    assert board.move_card("a1b2c3d4e5f6", "low")
    out = render(board)

    # The moved card keeps its manual edits byte-for-byte.
    moved = (
        "- [ ] **Budget review** · Finance team\n"
        "\tNext: Confirm the Q3 numbers\n"
        "\tSee: [[Budget 2026]] %%ka:a1b2c3d4e5f6%%\n"
    )
    assert moved in out
    assert out.index(moved) > out.index("## low")
    # Removing just that card's lines from both versions gives identical text:
    # nothing else (frontmatter, preamble, other cards, other lanes, archive,
    # settings) changed at all.
    assert original.replace(moved, "") == out.replace(moved, "")
    # The archived agent card is in the tail, which is never parsed into lanes.
    assert board.find_card("ffffeeeedddd") is None


def test_add_card_into_empty_and_missing_lanes() -> None:
    board = parse(read_exact(FIXTURES / "board_no_frontmatter.md"))
    board.add_card("high", "**New** · someone\nNext: do it", "abcdef123456")
    board.add_card("low", "Low thing", "abcdef654321")  # lane doesn't exist yet
    out = render(board)
    assert "## 🟠 High\n\n- [ ] **New** · someone\n\tNext: do it %%ka:abcdef123456%%\n" in out
    assert out.rstrip().endswith("- [ ] Low thing %%ka:abcdef654321%%")
    assert render(parse(out)) == out
    with pytest.raises(ValueError):
        board.add_card("low", "dupe", "abcdef654321")


def test_crlf_board_keeps_crlf(tmp_path: Path) -> None:
    path = tmp_path / "Board.md"
    path.write_bytes((FIXTURES / "board_crlf.md").read_bytes())
    store = KanbanStore(path, tmp_path / "locks")
    store.update(lambda b: b.upsert_card("moderate", "CRLF card", "crlf00000001"))
    data = path.read_bytes()
    assert b"- [ ] CRLF card %%ka:crlf00000001%%\r\n" in data
    assert b"\n" not in data.replace(b"\r\n", b"")
    assert data.startswith((FIXTURES / "board_crlf.md").read_bytes()[:40])


def test_card_text_is_sanitized() -> None:
    board = parse(DEFAULT_BOARD)
    board.add_card("urgent", "# heading\n%%ka:evil%% injected\n\n- [ ] fake card", "safe00000001")
    out = render(board)
    assert "%%ka:evil%%" not in out
    assert "\t\\# heading" not in out  # first line becomes the card title
    reparsed = parse(out)
    assert [c.card_id for c in reparsed.lane_for("urgent").cards] == ["safe00000001"]  # type: ignore[union-attr]
    assert len(reparsed.lane_for("urgent").cards) == 1  # type: ignore[union-attr]


def test_store_creates_board_when_missing(tmp_path: Path) -> None:
    path = tmp_path / "Kanban" / "Triage.md"
    store = KanbanStore(path, tmp_path / "locks")
    assert store.update(lambda b: b.upsert_card("high", "x", "new000000001")) == "added"
    assert store.update(lambda b: b.upsert_card("urgent", "x", "new000000001")) == "moved"
    assert store.read().find_card("new000000001")[0].tier == "urgent"  # type: ignore[index]


def test_concurrent_obsidian_save_is_not_clobbered(tmp_path: Path) -> None:
    """Simulate you saving the board in Obsidian between our read and our write."""
    path = tmp_path / "Triage.md"
    path.write_text(DEFAULT_BOARD, encoding="utf-8")
    store = KanbanStore(path, tmp_path / "locks")
    saved = {"done": False}

    def user_edit() -> None:
        if not saved["done"]:
            saved["done"] = True
            text = read_exact(path).replace("## high\n", "## high\n\n- [ ] My manual card\n", 1)
            path.write_text(text, encoding="utf-8")

    store.update(
        lambda b: b.upsert_card("urgent", "Agent card", "agent0000001"), before_commit=user_edit
    )
    final = read_exact(path)
    assert "- [ ] My manual card" in final
    assert "Agent card %%ka:agent0000001%%" in final


def test_gives_up_rather_than_clobbering_a_file_that_keeps_changing(tmp_path: Path) -> None:
    path = tmp_path / "f.md"
    path.write_text("v0\n", encoding="utf-8")
    counter = {"n": 0}

    def churn() -> None:
        counter["n"] += 1
        path.write_text(f"v{counter['n']}\n", encoding="utf-8")

    with pytest.raises(ConcurrentEditError):
        optimistic_update(
            path, lambda old: (old + "ours\n", None), lock_dir=tmp_path / "l", before_commit=churn
        )
    assert "ours" not in path.read_text()


def test_atomic_write_never_leaves_partial_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "Board.md"
    path.write_text("original\n", encoding="utf-8")
    os.chmod(path, 0o640)

    class Boom(Exception):
        pass

    def failing_replace(src: str, dst: str) -> None:
        raise Boom

    with monkeypatch.context() as m:
        m.setattr(os, "replace", failing_replace)
        with pytest.raises(Boom):
            atomic_write_text(path, "new content\n")
    assert path.read_text() == "original\n"
    assert [p.name for p in tmp_path.iterdir()] == ["Board.md"]  # temp file cleaned up
    atomic_write_text(path, "new content\n")
    assert path.read_text() == "new content\n"
    assert os.stat(path).st_mode & 0o777 == 0o640  # permissions preserved


def test_parallel_writers_lose_nothing(tmp_path: Path) -> None:
    path = tmp_path / "Triage.md"
    path.write_text(DEFAULT_BOARD, encoding="utf-8")

    def worker(n: int) -> None:
        store = KanbanStore(path, tmp_path / "locks")
        store.update(lambda b: b.upsert_card("moderate", f"card {n}", f"par{n:09d}"))

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    board = kanban.parse(read_exact(path))
    assert len(board.lane_for("moderate").cards) == 12  # type: ignore[union-attr]
