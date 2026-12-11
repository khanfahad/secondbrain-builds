from pathlib import Path

from core.models import Kind, SourceResult, Status
from core.state import StateDB
from helpers import rec, scored


def test_upsert_seen_and_closing_alert_is_sticky(tmp_path: Path) -> None:
    db = StateDB(tmp_path / "s.db")
    r = rec()
    assert db.seen(r.item_id) is None
    db.upsert_item(scored(r, status=Status.CLOSING_SOON), "2026-12-10T07:00:00Z")
    info = db.seen(r.item_id)
    assert info is not None and info.closing_alerted
    db.upsert_item(scored(r, status=Status.SEEN), "2026-12-11T07:00:00Z")
    info2 = db.seen(r.item_id)
    assert info2 is not None and info2.closing_alerted  # MAX(): never reset
    back = db.get_item(r.item_id)
    assert back is not None and back.record.verified_url == r.verified_url
    db.close()


def test_actions_and_source_health(tmp_path: Path) -> None:
    db = StateDB(tmp_path / "s.db")
    r = rec()
    db.upsert_item(scored(r), "2026-12-10T07:00:00Z")
    db.record_action(r.item_id, "dismiss", 4242, "2026-12-10T08:00:00Z")
    info = db.seen(r.item_id)
    assert info is not None and info.user_action == "dismiss"

    bad = SourceResult("j1", "Journal One", "https://example.org/j1", False, 403, "blocked")
    db.record_source(Kind.CFP, bad, "2026-12-10T07:00:00Z")
    db.record_source(Kind.CFP, bad, "2026-12-11T07:00:00Z")
    row = next(h for h in db.health() if h.source_id == "j1")
    assert row.consecutive_failures == 2 and row.last_http_status == 403
    good = SourceResult("j1", "Journal One", "https://example.org/j1", True, 200)
    db.record_source(Kind.CFP, good, "2026-12-12T07:00:00Z")
    row = next(h for h in db.health() if h.source_id == "j1")
    assert row.consecutive_failures == 0
    db.close()


def test_wal_and_reopen(tmp_path: Path) -> None:
    p = tmp_path / "nested" / "s.db"
    db = StateDB(p)
    db.upsert_item(scored(rec()), "2026-12-10T07:00:00Z")
    db.close()
    db2 = StateDB(p)
    assert db2.conn.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 1
    assert db2.conn.execute("PRAGMA journal_mode").fetchone()[0].lower() == "wal"
    db2.close()
