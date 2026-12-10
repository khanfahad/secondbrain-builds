"""Parser and writer for Obsidian Kanban plugin boards with four tier lanes.

Design rule: everything this module does not explicitly change is written back
byte-for-byte. The board is split into

    frontmatter | preamble | lanes (heading + entries) | tail

where *entries* are cards (``- [ ] ...`` plus indented continuation lines) or raw
lines (blank lines, ``**Complete**`` markers, anything else). The tail starts at
the archive separator (``***``) or the ``%% kanban:settings`` block and is never
touched. ``render(parse(text)) == text`` for any input.

Cards this bundle creates carry a hidden Obsidian comment ``%%ka:<id>%%``. Only
those cards are ever moved; your own cards are left exactly where you put them.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TypeVar

from kanban_core.models import TIERS, Tier
from obsidian.atomic import optimistic_update, read_exact

T = TypeVar("T")

CARD_START = re.compile(r"^- \[[^\]]\](?: |$)")
CARD_ID = re.compile(r"%%ka:([A-Za-z0-9_-]{4,64})%%")
HEADING = re.compile(r"^##\s+(.*?)\s*$")
TAIL_START = re.compile(r"^(?:\*\*\*\s*|%% kanban:settings\s*)$")

DEFAULT_BOARD = """---

kanban-plugin: board

---

## urgent



## high



## moderate



## low




%% kanban:settings
```
{"kanban-plugin":"board","list-collapse":[false,false,false,false]}
```
%%
"""


@dataclass
class Card:
    lines: list[str]

    @property
    def text(self) -> str:
        return "".join(self.lines)

    @property
    def card_id(self) -> str | None:
        m = CARD_ID.search(self.text)
        return m.group(1) if m else None

    @property
    def done(self) -> bool:
        return self.lines[0][3:4].lower() == "x"


@dataclass
class RawLine:
    line: str


Entry = Card | RawLine


@dataclass
class Lane:
    heading: str  # the full raw heading line, including its newline
    entries: list[Entry] = field(default_factory=list)

    @property
    def title(self) -> str:
        m = HEADING.match(self.heading.rstrip("\r\n"))
        return m.group(1) if m else ""

    @property
    def tier(self) -> Tier | None:
        # "urgent", "Urgent", "🔴 Urgent" and "Urgent:" all map; "Urgent-ish" doesn't.
        t = re.sub(r"[^a-z ]", "", self.title.lower()).strip()
        for tier in TIERS:
            if t == tier:
                return tier
        return None

    @property
    def cards(self) -> list[Card]:
        return [e for e in self.entries if isinstance(e, Card)]


@dataclass
class Board:
    frontmatter: str
    preamble: str
    lanes: list[Lane]
    tail: str
    newline: str = "\n"

    def lane_for(self, tier: Tier) -> Lane | None:
        for lane in self.lanes:
            if lane.tier == tier:
                return lane
        return None

    def find_card(self, card_id: str) -> tuple[Lane, Card] | None:
        for lane in self.lanes:
            for card in lane.cards:
                if card.card_id == card_id:
                    return lane, card
        return None

    def ensure_lane(self, tier: Tier) -> Lane:
        existing = self.lane_for(tier)
        if existing is not None:
            return existing
        nl = self.newline
        lane = Lane(heading=f"## {tier}{nl}", entries=[RawLine(nl), RawLine(nl)])
        order = TIERS.index(tier)
        insert_at = 0
        for i, other in enumerate(self.lanes):
            if other.tier is not None and TIERS.index(other.tier) < order:
                insert_at = i + 1
        if insert_at > 0:
            _ensure_blank_line_end(self.lanes[insert_at - 1], nl)
        elif self.lanes == [] and self.preamble and not self.preamble.endswith(nl + nl):
            self.preamble += nl
        self.lanes.insert(insert_at, lane)
        return lane

    def add_card(self, tier: Tier, text: str, card_id: str, *, done: bool = False) -> Card:
        if self.find_card(card_id) is not None:
            raise ValueError(f"card {card_id} already on the board")
        card = Card(lines=_card_lines(text, card_id, self.newline, done=done))
        _insert_card(self.ensure_lane(tier), card, self.newline)
        return card

    def move_card(self, card_id: str, tier: Tier) -> bool:
        """Move an agent card (identified by its id) to ``tier``. Returns False if absent.
        The card's text, including any manual edits, is moved untouched."""
        found = self.find_card(card_id)
        if found is None:
            return False
        lane, card = found
        if lane.tier == tier:
            return True
        lane.entries.remove(card)
        _insert_card(self.ensure_lane(tier), card, self.newline)
        return True

    def upsert_card(self, tier: Tier, text: str, card_id: str) -> str:
        if self.move_card(card_id, tier):
            return "moved"
        self.add_card(tier, text, card_id)
        return "added"


def _ensure_blank_line_end(lane: Lane, nl: str) -> None:
    tail_blanks = 0
    for e in reversed(lane.entries):
        if isinstance(e, RawLine) and e.line.strip() == "":
            tail_blanks += 1
        else:
            break
    while tail_blanks < 1:
        lane.entries.append(RawLine(nl))
        tail_blanks += 1


def _insert_card(lane: Lane, card: Card, nl: str) -> None:
    last_card = max((i for i, e in enumerate(lane.entries) if isinstance(e, Card)), default=None)
    if last_card is not None:
        lane.entries.insert(last_card + 1, card)
        return
    # Empty lane: keep one blank line between heading and the first card.
    idx = 0
    if lane.entries and isinstance(lane.entries[0], RawLine) and lane.entries[0].line.strip() == "":
        idx = 1
    else:
        lane.entries.insert(0, RawLine(nl))
        idx = 1
    lane.entries.insert(idx, card)
    if not any(isinstance(e, RawLine) and e.line.strip() == "" for e in lane.entries[idx + 1 :]):
        lane.entries.append(RawLine(nl))


def sanitize_card_text(text: str) -> str:
    text = text.replace("%%", "%").replace("\r", " ")
    lines = [ln.strip() for ln in text.split("\n")]
    lines = [ln for ln in lines if ln]
    cleaned = []
    for ln in lines:
        if ln.startswith("#"):
            ln = "\\" + ln
        cleaned.append(ln)
    return "\n".join(cleaned)[:1000] or "(untitled)"


def _card_lines(text: str, card_id: str, nl: str, *, done: bool) -> list[str]:
    body = sanitize_card_text(text).split("\n")
    box = "x" if done else " "
    lines = [f"- [{box}] {body[0]}"]
    lines.extend(f"\t{ln}" for ln in body[1:])
    lines[-1] += f" %%ka:{card_id}%%"
    return [ln + nl for ln in lines]


def parse(text: str) -> Board:
    lines = text.splitlines(keepends=True)
    newline = "\r\n" if lines and lines[0].endswith("\r\n") else "\n"
    i = 0
    frontmatter = ""
    if lines and lines[0].lstrip("﻿").rstrip("\r\n") == "---":
        for j in range(1, len(lines)):
            if lines[j].rstrip("\r\n") == "---":
                frontmatter = "".join(lines[: j + 1])
                i = j + 1
                break
    preamble_lines: list[str] = []
    lanes: list[Lane] = []
    tail = ""
    current: Lane | None = None
    while i < len(lines):
        line = lines[i]
        bare = line.rstrip("\r\n")
        if TAIL_START.match(bare):
            tail = "".join(lines[i:])
            break
        if HEADING.match(bare):
            current = Lane(heading=line)
            lanes.append(current)
            i += 1
            continue
        if current is None:
            preamble_lines.append(line)
            i += 1
            continue
        if CARD_START.match(bare):
            card_lines = [line]
            i += 1
            while i < len(lines) and lines[i][:1] in (" ", "\t"):
                card_lines.append(lines[i])
                i += 1
            current.entries.append(Card(card_lines))
            continue
        current.entries.append(RawLine(line))
        i += 1
    return Board(frontmatter, "".join(preamble_lines), lanes, tail, newline)


def render(board: Board) -> str:
    out = [board.frontmatter, board.preamble]
    for lane in board.lanes:
        out.append(lane.heading)
        for e in lane.entries:
            out.append(e.text if isinstance(e, Card) else e.line)
    out.append(board.tail)
    return "".join(out)


class KanbanStore:
    """Read-modify-write access to one board file with concurrency protection."""

    def __init__(self, path: Path, lock_dir: Path, default_board: str = DEFAULT_BOARD) -> None:
        self.path = path
        self.lock_dir = lock_dir
        self.default_board = default_board

    def read(self) -> Board:
        try:
            return parse(read_exact(self.path))
        except FileNotFoundError:
            return parse(self.default_board)

    def update(
        self, mutate: Callable[[Board], T], *, before_commit: Callable[[], None] | None = None
    ) -> T:
        def transform(old: str) -> tuple[str, T]:
            board = parse(old)
            result = mutate(board)
            return render(board), result

        return optimistic_update(
            self.path,
            transform,
            lock_dir=self.lock_dir,
            default=self.default_board,
            before_commit=before_commit,
        )
