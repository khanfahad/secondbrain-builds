from datetime import UTC, date, datetime

import pytest

from core.dates import (
    days_left,
    deadline_from_field,
    doha_today,
    extract_deadline,
    is_expired,
    parse_date_string,
    utc_iso,
)
from core.models import VERIFY

TODAY = date(2026, 12, 10)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("March 15, 2027", date(2027, 3, 15)),
        ("15 March 2027", date(2027, 3, 15)),
        ("Sept 3, 2027", date(2027, 9, 3)),
        ("2027-01-31", date(2027, 1, 31)),
        ("03/15/2027", date(2027, 3, 15)),
        ("1st February 2027", date(2027, 2, 1)),
        ("May 2027", None),  # month-only is never a deadline
        ("soon", None),
    ],
)
def test_parse_date_string(raw: str, expected: date | None) -> None:
    assert parse_date_string(raw) == expected


def test_extract_deadline_keyword_then_date() -> None:
    d = extract_deadline("Submission deadline: 31 March 2027. Other text.", TODAY)
    assert d.when == date(2027, 3, 31)
    assert "31 March 2027" in d.raw


def test_extract_deadline_apa_style_date_then_keyword_picks_earliest_future() -> None:
    text = (
        "January 20, 2027: deadline for letters of intent "
        "June 30, 2027: deadline for manuscript submissions"
    )
    assert extract_deadline(text, TODAY).when == date(2027, 1, 20)


def test_extract_deadline_all_past_returns_latest_past() -> None:
    text = "Deadline: January 5, 2025. Extended deadline: March 1, 2026."
    d = extract_deadline(text, TODAY)
    assert d.when == date(2026, 3, 1)
    assert is_expired(d.when, TODAY)


def test_extract_deadline_rolling_and_missing() -> None:
    assert extract_deadline("Apply anytime through the portal.", TODAY).rolling
    missing = extract_deadline("A grant about families. Published 12 March 2026.", TODAY)
    assert missing.raw == VERIFY and missing.when is None
    assert extract_deadline("", TODAY).raw == VERIFY


def test_deadline_from_field() -> None:
    assert deadline_from_field("03/15/2027", TODAY).when == date(2027, 3, 15)
    assert deadline_from_field("", TODAY).raw == VERIFY
    assert deadline_from_field(None, TODAY).raw == VERIFY
    assert deadline_from_field("n/a", TODAY).raw == VERIFY
    assert deadline_from_field("Apply anytime", TODAY).rolling


def test_doha_day_boundary_and_utc_iso() -> None:
    # 22:30 UTC on Dec 10 is already Dec 11 in Doha (UTC+3)
    assert doha_today(datetime(2026, 12, 10, 22, 30, tzinfo=UTC)) == date(2026, 12, 11)
    assert utc_iso(datetime(2026, 12, 10, 7, 0, tzinfo=UTC)) == "2026-12-10T07:00:00Z"


def test_expiry_helpers() -> None:
    assert is_expired(date(2026, 12, 9), TODAY)
    assert not is_expired(TODAY, TODAY)  # deadline today is still open
    assert not is_expired(None, TODAY)
    assert days_left(date(2027, 1, 9), TODAY) == 30
    assert days_left(None, TODAY) is None
