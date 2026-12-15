"""Tests for the schedule parser. Run: pytest"""

from datetime import date, datetime
from zoneinfo import ZoneInfo

from bot.utils.time_parse import (
    ParseError,
    parse_date,
    parse_when,
    parse_when_for_edit,
    parse_when_or_date,
)

TZ = ZoneInfo("Europe/Paris")
LA_TZ = ZoneInfo("America/Los_Angeles")
# Freeze "now" for reproducible tests: Wednesday 26/08/2026, 18:00.
NOW = datetime(2026, 8, 26, 18, 0, tzinfo=TZ)
# Saturday Dec 5, 2026, 17:57 Pacific (the exact date Gwendolyn hit the bug).
LA_NOW = datetime(2026, 12, 5, 17, 57, tzinfo=LA_TZ)


def p(text):
    return parse_when(text, TZ, now=NOW)


def test_time_only():
    assert p("21:00") == datetime(2026, 8, 26, 21, 0, tzinfo=TZ)
    assert p("21h") == datetime(2026, 8, 26, 21, 0, tzinfo=TZ)
    assert p("21h30") == datetime(2026, 8, 26, 21, 30, tzinfo=TZ)
    assert p("21:30") == datetime(2026, 8, 26, 21, 30, tzinfo=TZ)
    # 9:00 has already passed today -> tomorrow at 9:00.
    assert p("9:00") == datetime(2026, 8, 27, 9, 0, tzinfo=TZ)


def test_am_pm():
    assert p("9pm") == datetime(2026, 8, 26, 21, 0, tzinfo=TZ)
    assert p("9:30pm") == datetime(2026, 8, 26, 21, 30, tzinfo=TZ)
    assert p("9:30 PM") == datetime(2026, 8, 26, 21, 30, tzinfo=TZ)
    assert p("12am") == datetime(2026, 8, 27, 0, 0, tzinfo=TZ)  # midnight, passed
    assert p("tomorrow 12pm") == datetime(2026, 8, 27, 12, 0, tzinfo=TZ)


def test_keywords():
    assert p("tomorrow 21:00") == datetime(2026, 8, 27, 21, 0, tzinfo=TZ)
    assert p("today 20:30") == datetime(2026, 8, 26, 20, 30, tzinfo=TZ)
    # French keywords are kept as aliases.
    assert p("demain 21h") == datetime(2026, 8, 27, 21, 0, tzinfo=TZ)
    assert p("aujourd'hui 20h30") == datetime(2026, 8, 26, 20, 30, tzinfo=TZ)


def test_dates():
    assert p("30/08 21:00") == datetime(2026, 8, 30, 21, 0, tzinfo=TZ)
    assert p("30/08/2026 21:00") == datetime(2026, 8, 30, 21, 0, tzinfo=TZ)
    assert p("30/08 9pm") == datetime(2026, 8, 30, 21, 0, tzinfo=TZ)
    # 01/01 has passed this year -> next year.
    assert p("01/01 20:00") == datetime(2027, 1, 1, 20, 0, tzinfo=TZ)


def test_parse_date():
    def pd(t):
        return parse_date(t, TZ, now=NOW)

    assert pd("30/08") == date(2026, 8, 30)
    assert pd("30/08/2026") == date(2026, 8, 30)
    assert pd("today") == date(2026, 8, 26)
    assert pd("tomorrow") == date(2026, 8, 27)
    assert pd("demain") == date(2026, 8, 27)  # French alias
    # Date without a year already passed this year -> next year.
    assert pd("01/01") == date(2027, 1, 1)
    for bad in ("", "yesterday", "32/01", "31/02", "01/01/2020"):
        try:
            pd(bad)
        except ParseError:
            pass
        else:
            raise AssertionError(f"{bad!r} should have been rejected")


def test_parse_when_or_date():
    def pwd(t):
        return parse_when_or_date(t, TZ, now=NOW)

    # Whole days come back at midnight with has_time=False.
    assert pwd("30/08") == (datetime(2026, 8, 30, 0, 0, tzinfo=TZ), False)
    assert pwd("tomorrow") == (datetime(2026, 8, 27, 0, 0, tzinfo=TZ), False)
    # Exact moments keep their time.
    assert pwd("30/08 14:00") == (datetime(2026, 8, 30, 14, 0, tzinfo=TZ), True)
    assert pwd("tomorrow 18h") == (datetime(2026, 8, 27, 18, 0, tzinfo=TZ), True)
    assert pwd("21h") == (datetime(2026, 8, 26, 21, 0, tzinfo=TZ), True)
    for bad in ("", "gibberish", "30/08 25:00"):
        try:
            pwd(bad)
        except ParseError:
            pass
        else:
            raise AssertionError(f"{bad!r} should have been rejected")


def test_errors():
    for bad in (
        "",
        "gibberish",
        "25:00",
        "12:75",
        "31/02 20:00",
        "13pm",
        "21",
        "today 9:00",
        "tomorrow",
        "30/08/2020 21:00",
    ):
        try:
            p(bad)
        except ParseError:
            pass
        else:
            raise AssertionError(f"{bad!r} should have been rejected")


def test_us_mdy_and_unambiguous_numeric_dates():
    # In Pacific/Americas timezones, 12/6 means Dec 6 (never June 12).
    assert parse_when("12/6 8pm", LA_TZ, now=LA_NOW) == datetime(
        2026, 12, 6, 20, 0, tzinfo=LA_TZ
    )
    assert parse_when("12/06 20:00", LA_TZ, now=LA_NOW) == datetime(
        2026, 12, 6, 20, 0, tzinfo=LA_TZ
    )
    assert parse_when("12-14 10pm", LA_TZ, now=LA_NOW) == datetime(
        2026, 12, 14, 22, 0, tzinfo=LA_TZ
    )
    # French locale always keeps DD/MM even in an Americas timezone.
    assert parse_when("06/12 20:00", LA_TZ, now=LA_NOW, lang="fr") == datetime(
        2026, 12, 6, 20, 0, tzinfo=LA_TZ
    )
    # Second number > 12 is unambiguously MM/DD even in Europe/Paris.
    assert parse_when("12/15 20:00", TZ, now=NOW) == datetime(
        2026, 12, 15, 20, 0, tzinfo=TZ
    )
    # ISO YYYY-MM-DD works everywhere.
    assert parse_when("2026-12-06 8pm", LA_TZ, now=LA_NOW) == datetime(
        2026, 12, 6, 20, 0, tzinfo=LA_TZ
    )


def test_month_names_weekdays_connectors_and_shorthand():
    assert parse_when("Dec 6 8pm", LA_TZ, now=LA_NOW) == datetime(
        2026, 12, 6, 20, 0, tzinfo=LA_TZ
    )
    assert parse_when("December 6th at 8:30pm", LA_TZ, now=LA_NOW) == datetime(
        2026, 12, 6, 20, 30, tzinfo=LA_TZ
    )
    assert parse_when("6 Dec, 2026 @ 20:00", LA_TZ, now=LA_NOW) == datetime(
        2026, 12, 6, 20, 0, tzinfo=LA_TZ
    )
    assert parse_when("tomorrow at 8pm", LA_TZ, now=LA_NOW) == datetime(
        2026, 12, 6, 20, 0, tzinfo=LA_TZ
    )
    assert parse_when("tmr 8pm", LA_TZ, now=LA_NOW) == datetime(
        2026, 12, 6, 20, 0, tzinfo=LA_TZ
    )
    assert parse_when("tonight 9pm", LA_TZ, now=LA_NOW) == datetime(
        2026, 12, 5, 21, 0, tzinfo=LA_TZ
    )
    assert parse_when("Sunday 8pm", LA_TZ, now=LA_NOW) == datetime(
        2026, 12, 6, 20, 0, tzinfo=LA_TZ
    )
    assert parse_when("fri 10pm", LA_TZ, now=LA_NOW) == datetime(
        2026, 12, 11, 22, 0, tzinfo=LA_TZ
    )
    # Same weekday whose time already passed rolls forward 7 days.
    assert parse_when("sat 3pm", LA_TZ, now=LA_NOW) == datetime(
        2026, 12, 12, 15, 0, tzinfo=LA_TZ
    )
    assert parse_when("next sat 8pm", LA_TZ, now=LA_NOW) == datetime(
        2026, 12, 12, 20, 0, tzinfo=LA_TZ
    )
    # French weekdays, months, and "à" connector.
    assert parse_when("vendredi à 21h", TZ, now=NOW, lang="fr") == datetime(
        2026, 8, 28, 21, 0, tzinfo=TZ
    )
    assert parse_when("6 déc 20h", LA_TZ, now=LA_NOW, lang="fr") == datetime(
        2026, 12, 6, 20, 0, tzinfo=LA_TZ
    )


def test_trailing_timezone_abbreviations_convert_to_server_tz():
    # 10pm EST in December = 7pm PST (America/Los_Angeles).
    assert parse_when("Dec 6 10pm EST", LA_TZ, now=LA_NOW) == datetime(
        2026, 12, 6, 19, 0, tzinfo=LA_TZ
    )
    assert parse_when("tomorrow 8pm PST", LA_TZ, now=LA_NOW) == datetime(
        2026, 12, 6, 20, 0, tzinfo=LA_TZ
    )
    assert parse_when("Dec 7 04:00 UTC", LA_TZ, now=LA_NOW) == datetime(
        2026, 12, 6, 20, 0, tzinfo=LA_TZ
    )


def test_parse_when_for_edit_preserves_untouched_date_or_time():
    # Event currently set to Sat Dec 5 at 8:00pm PST.
    existing = int(datetime(2026, 12, 5, 20, 0, tzinfo=LA_TZ).timestamp())
    # Date-only edit ("tomorrow", "Sunday", "12/6", "Dec 6") keeps 8:00pm!
    for text in ("tomorrow", "tmr", "Sunday", "12/6", "Dec 6"):
        assert parse_when_for_edit(
            text, LA_TZ, existing_starts_at=existing, now=LA_NOW
        ) == datetime(2026, 12, 6, 20, 0, tzinfo=LA_TZ)

    # Time-only edit ("6pm") on a future raid (Sat Dec 12 10pm) keeps Sat Dec 12!
    future_sat = int(datetime(2026, 12, 12, 22, 0, tzinfo=LA_TZ).timestamp())
    assert parse_when_for_edit(
        "6pm", LA_TZ, existing_starts_at=future_sat, now=LA_NOW
    ) == datetime(2026, 12, 12, 18, 0, tzinfo=LA_TZ)
    # Time-only with explicit TZ also keeps the event's date.
    assert parse_when_for_edit(
        "9pm EST", LA_TZ, existing_starts_at=future_sat, now=LA_NOW
    ) == datetime(2026, 12, 12, 18, 0, tzinfo=LA_TZ)
