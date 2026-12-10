"""SQLite state: seen items (dedup), source health, runs and Telegram actions."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from .models import Assessment, Kind, ScoredRecord, SourceResult, Status, VerifiedRecord

SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS items (
    item_id         TEXT PRIMARY KEY,
    kind            TEXT NOT NULL,
    source_id       TEXT NOT NULL,
    source_name     TEXT NOT NULL,
    title           TEXT NOT NULL,
    verified_url    TEXT NOT NULL,
    deadline_raw    TEXT NOT NULL,
    deadline_date   TEXT,
    eligibility_raw TEXT NOT NULL,
    scraped_at_utc  TEXT NOT NULL,
    first_seen_utc  TEXT NOT NULL,
    last_seen_utc   TEXT NOT NULL,
    closing_alerted INTEGER NOT NULL DEFAULT 0,
    fit_score       INTEGER,
    summary         TEXT,
    score_method    TEXT,
    status          TEXT,
    user_action     TEXT,
    action_at_utc   TEXT
);
CREATE TABLE IF NOT EXISTS source_health (
    source_id            TEXT PRIMARY KEY,
    kind                 TEXT NOT NULL,
    name                 TEXT NOT NULL,
    url                  TEXT NOT NULL,
    last_checked_utc     TEXT NOT NULL,
    last_ok_utc          TEXT,
    last_http_status     INTEGER,
    last_error           TEXT,
    consecutive_failures INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS source_events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id   TEXT NOT NULL,
    checked_utc TEXT NOT NULL,
    ok          INTEGER NOT NULL,
    http_status INTEGER,
    error       TEXT
);
CREATE TABLE IF NOT EXISTS runs (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    kind             TEXT NOT NULL,
    started_utc      TEXT NOT NULL,
    items            INTEGER NOT NULL,
    sources_failed   INTEGER NOT NULL,
    digest_path      TEXT
);
CREATE TABLE IF NOT EXISTS actions (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    item_id  TEXT NOT NULL,
    action   TEXT NOT NULL,
    user_id  INTEGER NOT NULL,
    at_utc   TEXT NOT NULL
);
"""


@dataclass(frozen=True, slots=True)
class SeenInfo:
    first_seen_utc: str
    closing_alerted: bool
    user_action: str | None


@dataclass(frozen=True, slots=True)
class HealthRow:
    source_id: str
    kind: str
    name: str
    url: str
    last_checked_utc: str
    last_ok_utc: str | None
    last_http_status: int | None
    last_error: str | None
    consecutive_failures: int


class StateDB:
    def __init__(self, path: Path) -> None:
        self.path = path
        if str(path) != ":memory:":
            path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path))
        self.conn.row_factory = sqlite3.Row
        self.conn.executescript(SCHEMA)

    def close(self) -> None:
        self.conn.close()

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        with self.conn:
            yield self.conn

    # ------------------------------------------------------------------ items
    def seen(self, item_id: str) -> SeenInfo | None:
        row = self.conn.execute(
            "SELECT first_seen_utc, closing_alerted, user_action FROM items WHERE item_id=?",
            (item_id,),
        ).fetchone()
        if row is None:
            return None
        return SeenInfo(row[0], bool(row[1]), row[2])

    def upsert_item(self, sr: ScoredRecord, now_utc: str) -> None:
        r = sr.record
        a = sr.assessment
        closing = 1 if sr.status is Status.CLOSING_SOON else 0
        with self.tx() as c:
            c.execute(
                """
                INSERT INTO items (item_id, kind, source_id, source_name, title, verified_url,
                    deadline_raw, deadline_date, eligibility_raw, scraped_at_utc,
                    first_seen_utc, last_seen_utc, closing_alerted, fit_score, summary,
                    score_method, status)
                VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(item_id) DO UPDATE SET
                    last_seen_utc=excluded.last_seen_utc,
                    deadline_raw=excluded.deadline_raw,
                    deadline_date=excluded.deadline_date,
                    scraped_at_utc=excluded.scraped_at_utc,
                    closing_alerted=MAX(items.closing_alerted, excluded.closing_alerted),
                    fit_score=excluded.fit_score,
                    summary=excluded.summary,
                    score_method=excluded.score_method,
                    status=excluded.status
                """,
                (
                    sr.item_id,
                    r.kind.value,
                    r.source_id,
                    r.source_name,
                    r.title,
                    r.verified_url,
                    r.deadline_raw,
                    r.deadline_date.isoformat() if r.deadline_date else None,
                    r.eligibility_raw,
                    r.scraped_at_utc,
                    now_utc,
                    now_utc,
                    closing,
                    a.fit_score,
                    a.summary,
                    a.method,
                    sr.status.value,
                ),
            )

    def touch_seen(self, item_id: str, now_utc: str) -> None:
        with self.tx() as c:
            c.execute("UPDATE items SET last_seen_utc=? WHERE item_id=?", (now_utc, item_id))

    def get_item(self, item_id: str) -> ScoredRecord | None:
        row = self.conn.execute("SELECT * FROM items WHERE item_id=?", (item_id,)).fetchone()
        if row is None:
            return None
        rec = VerifiedRecord(
            kind=Kind(row["kind"]),
            title=row["title"],
            source_id=row["source_id"],
            source_name=row["source_name"],
            verified_url=row["verified_url"],
            deadline_raw=row["deadline_raw"],
            scraped_at_utc=row["scraped_at_utc"],
            deadline_date=date.fromisoformat(row["deadline_date"])
            if row["deadline_date"]
            else None,
            eligibility_raw=row["eligibility_raw"],
        )
        assess = Assessment(
            int(row["fit_score"] or 1), row["summary"] or "", row["score_method"] or ""
        )
        return ScoredRecord(rec, assess, Status(row["status"] or Status.SEEN.value))

    def record_action(self, item_id: str, action: str, user_id: int, now_utc: str) -> None:
        with self.tx() as c:
            c.execute(
                "INSERT INTO actions (item_id, action, user_id, at_utc) VALUES (?,?,?,?)",
                (item_id, action, user_id, now_utc),
            )
            c.execute(
                "UPDATE items SET user_action=?, action_at_utc=? WHERE item_id=?",
                (action, now_utc, item_id),
            )

    # ----------------------------------------------------------------- health
    def record_source(self, kind: Kind, res: SourceResult, now_utc: str) -> None:
        with self.tx() as c:
            c.execute(
                "INSERT INTO source_events (source_id, checked_utc, ok, http_status, error) "
                "VALUES (?,?,?,?,?)",
                (res.source_id, now_utc, int(res.ok), res.http_status, res.error or None),
            )
            c.execute(
                """
                INSERT INTO source_health (source_id, kind, name, url, last_checked_utc,
                    last_ok_utc, last_http_status, last_error, consecutive_failures)
                VALUES (?,?,?,?,?,?,?,?,?)
                ON CONFLICT(source_id) DO UPDATE SET
                    name=excluded.name, url=excluded.url,
                    last_checked_utc=excluded.last_checked_utc,
                    last_ok_utc=COALESCE(excluded.last_ok_utc, source_health.last_ok_utc),
                    last_http_status=excluded.last_http_status,
                    last_error=excluded.last_error,
                    consecutive_failures=CASE WHEN excluded.consecutive_failures=0 THEN 0
                        ELSE source_health.consecutive_failures + 1 END
                """,
                (
                    res.source_id,
                    kind.value,
                    res.source_name,
                    res.url,
                    now_utc,
                    now_utc if res.ok else None,
                    res.http_status,
                    res.error or None,
                    0 if res.ok else 1,
                ),
            )

    def health(self, kind: Kind | None = None) -> list[HealthRow]:
        q = "SELECT * FROM source_health"
        args: tuple[str, ...] = ()
        if kind is not None:
            q += " WHERE kind=?"
            args = (kind.value,)
        rows = self.conn.execute(q + " ORDER BY source_id", args).fetchall()
        return [
            HealthRow(
                r["source_id"],
                r["kind"],
                r["name"],
                r["url"],
                r["last_checked_utc"],
                r["last_ok_utc"],
                r["last_http_status"],
                r["last_error"],
                int(r["consecutive_failures"]),
            )
            for r in rows
        ]

    def record_run(
        self, kind: Kind, started_utc: str, items: int, failed: int, digest: str | None
    ) -> None:
        with self.tx() as c:
            c.execute(
                "INSERT INTO runs (kind, started_utc, items, sources_failed, digest_path) "
                "VALUES (?,?,?,?,?)",
                (kind.value, started_utc, items, failed, digest),
            )
